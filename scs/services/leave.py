"""請假、調課與到期日延長（需求 3、10）。

- 請假：不扣堂；請假本身不會延長期限，須在到期日前調課
- 申請延長時間（v1.1.0）：任何原因（學生生病、出國、老師請假…）都可申請，每次可選 7／14／21／30 天（v1.1.4）、次數不限，
  需管理員以上核准；首頁可以勾選多筆一次核准（密碼只輸入一次）
- 課堂開始後才登記請假：需重新輸入密碼並寫原因（避免事後補登）
"""
from .. import audit, clock
from ..auth import reauthenticate
from ..config import DEFAULT_EXTENSION_DAYS, EXTENSION_DAY_CHOICES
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


EXTENSION_REASONS = ("學生生病／受傷", "學生出國／遠行", "家庭因素", "學校考試／課業", "老師請假", "其他")
EXTENSION_GRACE_DAYS = 30     # 到期後 30 天內仍可申請（核准後作廢的堂數恢復）


def request_extension(conn, session, payment_id, category, detail="", now=None, days=DEFAULT_EXTENSION_DAYS):
    """申請延長某筆繳費的到期日（v1.1.0）：選擇原因（選「其他」必須填寫說明），
    待管理員以上核准；核准後可以再申請，次數不限。同一筆繳費同時只能有一筆待核准的申請。
    v1.1.4：天數可選 7／14／21／30 天（原本固定 7 天）。
    """
    now = begin(conn, session, "extension_request", now)
    if days not in EXTENSION_DAY_CHOICES:
        raise ValidationError(f"延長天數只能選 {'／'.join(map(str, EXTENSION_DAY_CHOICES))} 天")
    if category not in EXTENSION_REASONS:
        raise ValidationError(f"請選擇延長原因：{'、'.join(EXTENSION_REASONS)}")
    detail = (detail or "").strip()
    if category == "其他" and not detail:
        raise ValidationError("原因選「其他」時，請填寫說明")
    reason = category + (f"：{detail}" if detail else "")
    p = row_or_error(conn, "SELECT p.*, s.name AS student FROM payments p JOIN enrollments e ON e.id = p.enrollment_id "
                     "JOIN students s ON s.id = e.student_id WHERE p.id = ?", (payment_id,), "找不到繳費紀錄")
    if p["voided_at"]:
        raise ValidationError("這筆繳費已經沖銷，不能申請延長")
    if p["refunded_at"]:
        raise ValidationError("這筆繳費已經退款，不能申請延長")
    b = payments.balance(conn, payment_id, now.date())
    if b.total - b.consumed <= 0:
        raise ValidationError("這筆繳費的堂數已經用完，不需要延長")
    if (now.date() - b.valid_until).days > EXTENSION_GRACE_DAYS:
        raise ValidationError(f"這筆繳費已經到期超過 {EXTENSION_GRACE_DAYS} 天，不能再申請延長")
    if conn.execute("SELECT 1 FROM payment_extensions WHERE payment_id = ? AND status = 'pending'",
                    (payment_id,)).fetchone():
        raise ValidationError("這筆繳費已經有一筆延長申請在等待核准")
    with transaction(conn):
        cur = conn.execute(
            "INSERT INTO payment_extensions(payment_id, leave_request_id, days, reason, requested_by, requested_at)"
            " VALUES (?,?,?,?,?,?)", (payment_id, None, days, reason, session.user_id, clock.ts(now)))
        audit.log(conn, session.user_id, "extension.request", "payment", payment_id,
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
    return _decide(conn, session, extension_id, approve, note, now)


def decide_extensions(conn, session, extension_ids, approve, password, note="", now=None):
    """批次核准／駁回（v1.1.4）：密碼只輸入一次，每一筆仍各自留下稽核紀錄。任何一筆失敗，整批都不寫入。"""
    now = begin(conn, session, "extension_decide", now)
    ids = list(dict.fromkeys(extension_ids))
    if not ids:
        raise ValidationError("請先勾選要處理的申請")
    reauthenticate(conn, session, password)
    with transaction(conn):
        return [_decide(conn, session, xid, approve, note, now) for xid in ids]


def _decide(conn, session, extension_id, approve, note, now):
    x = row_or_error(conn, "SELECT x.*, s.name AS student FROM payment_extensions x "
                     "JOIN payments p ON p.id = x.payment_id JOIN enrollments e ON e.id = p.enrollment_id "
                     "JOIN students s ON s.id = e.student_id WHERE x.id = ? AND x.status = 'pending'",
                     (extension_id,), "找不到待核准的延長申請（可能已經被別人處理了）")
    old = payments.valid_until(conn, x["payment_id"])
    status = "approved" if approve else "rejected"
    with transaction(conn):
        conn.execute("UPDATE payment_extensions SET status = ?, decided_by = ?, decided_at = ?, decision_note = ? "
                     "WHERE id = ?", (status, session.user_id, clock.ts(now), note, extension_id))
        new = payments.valid_until(conn, x["payment_id"])
        revived = approve and old < now.date() <= new
        if revived:      # 已到期作廢的堂數恢復：之後再到期會重新寫入作廢摘要
            conn.execute("UPDATE payments SET expired_logged = 0 WHERE id = ?", (x["payment_id"],))
        summary = (f"核准延長 {x['student']} 到期日 {x['days']} 天：{old.isoformat()} → {new.isoformat()}"
                   f"（原因：{x['reason']}）" + ("，原本已到期作廢的堂數恢復可用" if revived else "") if approve else
                   f"駁回 {x['student']} 的到期日延長申請（{x['days']} 天，原因：{x['reason']}）")
        audit.log(conn, session.user_id, f"extension.{status}", "payment", x["payment_id"],
                  before={"valid_until": old.isoformat()}, after={"valid_until": new.isoformat(), "note": note},
                  summary=summary, now=now)
    return new
