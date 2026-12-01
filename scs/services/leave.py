"""請假、調課與到期日延長（需求 3、10）。

- 學生事先請假：不扣堂，不延長期限，須在到期日前調課
- 老師請假：不扣學生堂數，可申請延長到期日，需最高管理員核准
- 課堂開始後才登記請假：需重新輸入密碼並寫原因（避免事後補登）
"""
from .. import audit, clock
from ..auth import reauthenticate
from ..config import DEFAULT_EXTENSION_DAYS
from ..db import transaction
from ..errors import ValidationError
from . import payments
from ._base import begin, need, row_or_error
from .attendance import PARTY_LABELS, active_checks
from .lessons import STATUS_LABELS, _notify_both, lesson_start

LEAVE_TYPES = ("病假", "事假", "其他")
NOTIFY_METHODS = ("電話", "LINE", "當面", "其他")


def request_leave(conn, session, lesson_id, party, leave_type, notify_method, reason, password=None, now=None):
    now = begin(conn, session, "leave", now)
    if party not in PARTY_LABELS:
        raise ValidationError("請假方必須是學生或老師")
    if leave_type not in LEAVE_TYPES:
        raise ValidationError(f"假別請選擇：{'、'.join(LEAVE_TYPES)}")
    if notify_method not in NOTIFY_METHODS:
        raise ValidationError(f"通知方式請選擇：{'、'.join(NOTIFY_METHODS)}")
    reason = need(reason, "請填寫請假原因")
    les = row_or_error(conn, "SELECT l.*, s.name AS student, t.name AS teacher FROM lessons l "
                       "JOIN enrollments e ON e.id = l.enrollment_id JOIN students s ON s.id = e.student_id "
                       "JOIN teachers t ON t.id = l.teacher_id WHERE l.id = ?", (lesson_id,), "找不到課堂")
    if les["status"] != "scheduled":
        raise ValidationError(f"課堂狀態為「{STATUS_LABELS[les['status']]}」，不能請假")
    if party in active_checks(conn, lesson_id):
        raise ValidationError(f"{PARTY_LABELS[party]}已經簽到，不能請假")
    in_advance = now < lesson_start(les)
    if not in_advance:
        reauthenticate(conn, session, password)

    who = les["student"] if party == "student" else f"{les['teacher']} 老師"
    when = f"{les['lesson_date']} {les['start_time']}"
    summary = None
    if party == "teacher":
        summary = f"老師請假：{les['teacher']}（{when}，學生 {les['student']}，{leave_type}）"
    if not in_advance:
        summary = (summary or f"學生請假：{les['student']}（{when}，{leave_type}）") + "【課堂開始後才登記】"
    with transaction(conn):
        cur = conn.execute(
            "INSERT INTO leave_requests(lesson_id, party, leave_type, notify_method, reason, is_in_advance,"
            " created_by, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (lesson_id, party, leave_type, notify_method, reason, int(in_advance), session.user_id, clock.ts(now)))
        conn.execute("UPDATE lessons SET status = 'leave', status_note = ? WHERE id = ?",
                     (f"{who}請假：{reason}", lesson_id))
        audit.log(conn, session.user_id, "leave.create", "lesson", lesson_id,
                  after={"party": party, "type": leave_type, "notify": notify_method, "reason": reason,
                         "in_advance": in_advance}, summary=summary, now=now)
        _notify_both(conn, lesson_id, "請假", now)
    return cur.lastrowid


def request_extension(conn, session, leave_request_id, reason, days=DEFAULT_EXTENSION_DAYS, now=None):
    """老師請假後，申請延長該筆繳費的到期日（待最高管理員核准）。"""
    now = begin(conn, session, "extension_request", now)
    reason = need(reason, "請填寫延長原因")
    if not isinstance(days, int) or not 1 <= days <= 60:
        raise ValidationError("延長天數需介於 1 到 60 天")
    lr = row_or_error(conn, "SELECT lr.*, l.payment_id FROM leave_requests lr JOIN lessons l ON l.id = lr.lesson_id "
                      "WHERE lr.id = ?", (leave_request_id,), "找不到請假紀錄")
    if lr["party"] != "teacher":
        raise ValidationError("只有老師因素的請假可以申請延長到期日")
    if conn.execute("SELECT 1 FROM payment_extensions WHERE leave_request_id = ? AND status != 'rejected'",
                    (leave_request_id,)).fetchone():
        raise ValidationError("這筆請假已經申請過延長")
    with transaction(conn):
        cur = conn.execute(
            "INSERT INTO payment_extensions(payment_id, leave_request_id, days, reason, requested_by, requested_at)"
            " VALUES (?,?,?,?,?,?)", (lr["payment_id"], leave_request_id, days, reason, session.user_id,
                                      clock.ts(now)))
        audit.log(conn, session.user_id, "extension.request", "payment", lr["payment_id"],
                  after={"days": days, "reason": reason}, now=now)
    return cur.lastrowid


def pending_extensions(conn):
    return conn.execute(
        "SELECT x.*, s.name AS student, u.display_name AS requested_by_name FROM payment_extensions x "
        "JOIN payments p ON p.id = x.payment_id JOIN enrollments e ON e.id = p.enrollment_id "
        "JOIN students s ON s.id = e.student_id JOIN users u ON u.id = x.requested_by "
        "WHERE x.status = 'pending' ORDER BY x.id").fetchall()


def decide_extension(conn, session, extension_id, approve, password, note="", now=None):
    now = begin(conn, session, "extension_decide", now)
    reauthenticate(conn, session, password)
    x = row_or_error(conn, "SELECT x.*, s.name AS student FROM payment_extensions x "
                     "JOIN payments p ON p.id = x.payment_id JOIN enrollments e ON e.id = p.enrollment_id "
                     "JOIN students s ON s.id = e.student_id WHERE x.id = ? AND x.status = 'pending'",
                     (extension_id,), "找不到待核准的延長申請")
    old = payments.valid_until(conn, x["payment_id"])
    status = "approved" if approve else "rejected"
    with transaction(conn):
        conn.execute("UPDATE payment_extensions SET status = ?, decided_by = ?, decided_at = ?, decision_note = ? "
                     "WHERE id = ?", (status, session.user_id, clock.ts(now), note, extension_id))
        new = payments.valid_until(conn, x["payment_id"])
        summary = (f"核准延長 {x['student']} 到期日 {x['days']} 天：{old.isoformat()} → {new.isoformat()}"
                   f"（原因：{x['reason']}）" if approve else
                   f"駁回 {x['student']} 的到期日延長申請（{x['days']} 天，原因：{x['reason']}）")
        audit.log(conn, session.user_id, f"extension.{status}", "payment", x["payment_id"],
                  before={"valid_until": old.isoformat()}, after={"valid_until": new.isoformat(), "note": note},
                  summary=summary, now=now)
    return new
