"""課堂簽到：學生到課 + 老師到課 兩者皆勾選，課堂才算完成（需求 5、6e）。"""
import platform

from .. import audit, clock
from ..auth import reauthenticate, require
from ..db import transaction
from ..errors import ValidationError
from ._base import begin, need, row_or_error
from .lessons import STATUS_LABELS, lesson_start

PARTY_LABELS = {"student": "學生", "teacher": "老師"}


def device_name():
    return platform.node() or "unknown"


def active_checks(conn, lesson_id):
    return {r["party"]: r for r in conn.execute(
        "SELECT a.*, u.display_name AS by_name FROM attendance a JOIN users u ON u.id = a.checked_by "
        "WHERE a.lesson_id = ? AND a.revoked_at IS NULL", (lesson_id,))}


def check_in(conn, session, lesson_id, party, late_reason=None, now=None):
    """勾選到課。非當天的課（補登）必須填寫原因；未來的課不能勾。"""
    now = begin(conn, session, "checkin", now)
    if party not in PARTY_LABELS:
        raise ValidationError("party 必須是 student 或 teacher")
    les = row_or_error(conn, "SELECT * FROM lessons WHERE id = ?", (lesson_id,), "找不到課堂")
    if les["status"] != "scheduled":
        raise ValidationError(f"課堂狀態為「{STATUS_LABELS[les['status']]}」，不能簽到")
    d = clock.parse_date(les["lesson_date"])
    if d > now.date():
        raise ValidationError("還沒到上課日，不能簽到")
    if d < now.date():
        need(late_reason, "補登過去日期的簽到，必須填寫原因")
    checks = active_checks(conn, lesson_id)
    if party in checks:
        raise ValidationError(f"{PARTY_LABELS[party]}已經簽到過了")
    with transaction(conn):
        conn.execute("INSERT INTO attendance(lesson_id, party, checked_at, checked_by, device) VALUES (?,?,?,?,?)",
                     (lesson_id, party, clock.ts(now), session.user_id, device_name()))
        completed = len(checks) + 1 == 2
        if completed:
            conn.execute("UPDATE lessons SET status = 'completed' WHERE id = ?", (lesson_id,))
        audit.log(conn, session.user_id, "attendance.check", "lesson", lesson_id,
                  after={"party": party, "late_reason": late_reason, "completed": completed}, now=now)
    return completed


def revoke_check(conn, session, lesson_id, party, reason, password=None, now=None):
    """取消勾選。已完成的課堂只有管理員以上可撤銷，且需重新輸入密碼。"""
    now = begin(conn, session, "checkin", now)
    reason = need(reason, "請填寫取消勾選的原因")
    les = row_or_error(conn, "SELECT * FROM lessons WHERE id = ?", (lesson_id,), "找不到課堂")
    if les["status"] not in ("scheduled", "completed"):
        raise ValidationError(f"課堂狀態為「{STATUS_LABELS[les['status']]}」，不能取消勾選")
    if les["status"] == "completed":
        require(session, "attendance_revoke_completed")
        reauthenticate(conn, session, password)
    checks = active_checks(conn, lesson_id)
    if party not in checks:
        raise ValidationError(f"{PARTY_LABELS[party]}尚未簽到")
    with transaction(conn):
        conn.execute("UPDATE attendance SET revoked_at = ?, revoked_by = ?, revoke_reason = ? WHERE id = ?",
                     (clock.ts(now), session.user_id, reason, checks[party]["id"]))
        summary = None
        if les["status"] == "completed":
            conn.execute("UPDATE lessons SET status = 'scheduled' WHERE id = ?", (lesson_id,))
            summary = f"撤銷已完成課堂 {les['lesson_date']} {les['start_time']} 的{PARTY_LABELS[party]}簽到（{reason}）"
        audit.log(conn, session.user_id, "attendance.revoke", "lesson", lesson_id,
                  after={"party": party, "reason": reason}, summary=summary, now=now)


def lesson_has_started(lesson, now):
    return now >= lesson_start(lesson)
