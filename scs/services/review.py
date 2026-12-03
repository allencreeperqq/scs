"""每日 21:00 核對（需求 9）。

- 21:00 起提示當天核對；必須在當天簽核
- 隔天不能補核對：有未核對日期時，系統對職員唯讀，管理員以上能處理並補簽（記錄為逾期）
"""
from datetime import time

from .. import audit, clock
from ..auth import reauthenticate
from ..config import DAILY_REVIEW_TIME
from ..db import transaction
from ..errors import ValidationError
from ._base import begin, need, row_or_error
from .attendance import active_checks
from .lessons import STATUS_LABELS, lesson_start, lessons_between

CATEGORY_LABELS = {
    "completed": "已完成", "only_student": "只有學生到課", "only_teacher": "只有老師到課",
    "none": "雙方都未簽到", "leave": "請假", "absent": "缺席（扣堂）",
}


def categorize(row):
    if row["status"] in ("completed", "leave", "absent"):
        return row["status"]
    if row["student_in"] and not row["teacher_in"]:
        return "only_student"
    if row["teacher_in"] and not row["student_in"]:
        return "only_teacher"
    return "none"


def day_overview(conn, day):
    """回傳 [(課堂資料, 分類)]，不含已取消。"""
    return [(r, categorize(r)) for r in lessons_between(conn, day, day)]


def unresolved(conn, day):
    return [(r, c) for r, c in day_overview(conn, day) if r["status"] == "scheduled"]


def is_reviewed(conn, day):
    return conn.execute("SELECT 1 FROM daily_reviews WHERE review_date = ?",
                        (clock.parse_date(day).isoformat(),)).fetchone() is not None


def is_review_due(conn, now=None):
    """UI 每分鐘呼叫：21:00 以後、今天有課、尚未簽核 → 跳出核對視窗。"""
    now = now or clock.now()
    if now.time() < time.fromisoformat(DAILY_REVIEW_TIME) or is_reviewed(conn, now.date()):
        return False
    return bool(day_overview(conn, now.date()))


def mark_absent(conn, session, lesson_id, now=None, reason=None):
    """學生未到、也沒有事先請假 → 缺席扣堂。老師即使有到也不計薪。reason：異動原因（必填）。"""
    now = begin(conn, session, "checkin", now)
    reason = need(reason, "請填寫標記缺席的原因")
    les = row_or_error(conn, "SELECT * FROM lessons WHERE id = ?", (lesson_id,), "找不到課堂")
    if les["status"] != "scheduled":
        raise ValidationError(f"課堂狀態為「{STATUS_LABELS[les['status']]}」，不能標記缺席")
    if now < lesson_start(les):
        raise ValidationError("課堂還沒開始，不能標記缺席")
    if "student" in active_checks(conn, lesson_id):
        raise ValidationError("學生已簽到，不能標記缺席")
    with transaction(conn):
        note = f"缺席扣堂：{reason}"
        conn.execute("UPDATE lessons SET status = 'absent', status_note = ? WHERE id = ?", (note, lesson_id))
        audit.log(conn, session.user_id, "lesson.absent", "lesson", lesson_id, after={"reason": reason}, now=now)


def exempt_day(conn, session, day, reason, password, now=None):
    """公休／停電／颱風等：管理員以上把某天標記為「豁免核對」，當天還沒處理的課一併取消（堂數退回），留下紀錄。

    用在「當天根本沒營業、沒辦法核對」的情況，解除隔天的唯讀鎖，不必一堂一堂處理。
    """
    from .lessons import _notify_both
    now = now or clock.now()
    day = clock.parse_date(day)
    if day > now.date():
        raise ValidationError("只能豁免今天或過去的日期")
    begin(conn, session, "unlock", now)
    reason = need(reason, "請填寫原因（例如：颱風停班停課、停電）")
    reauthenticate(conn, session, password)
    if is_reviewed(conn, day):
        raise ValidationError(f"{day.isoformat()} 已經核對過了")
    pending = conn.execute("SELECT id FROM lessons WHERE lesson_date = ? AND status = 'scheduled'",
                           (day.isoformat(),)).fetchall()
    with transaction(conn):
        for r in pending:
            if conn.execute("SELECT 1 FROM attendance WHERE lesson_id = ? AND revoked_at IS NULL", (r["id"],)).fetchone():
                raise ValidationError("這天已經有人簽到，表示有營業，請用一般核對處理")
            conn.execute("UPDATE lessons SET status = 'cancelled', status_note = ? WHERE id = ?",
                         (f"公休／豁免：{reason}", r["id"]))
            _notify_both(conn, r["id"], "課堂取消", now)
        conn.execute("INSERT INTO daily_reviews(review_date, reviewed_by, reviewed_at, is_late, late_reason, exempt_reason) "
                     "VALUES (?,?,?,?,?,?)", (day.isoformat(), session.user_id, clock.ts(now),
                                              int(day < now.date()), None, reason))
        audit.log(conn, session.user_id, "review.exempt", "daily_review", None,
                  after={"date": day.isoformat(), "reason": reason, "cancelled": len(pending)},
                  summary=f"{day.isoformat()} 豁免核對（{reason}），取消當天未上的 {len(pending)} 堂課", now=now)
    return len(pending)


def sign_review(conn, session, day, password, late_reason=None, now=None):
    """簽核某天的核對。當天由職員簽；過去的日期只有管理員以上能補簽（記為逾期）。"""
    now = now or clock.now()
    day = clock.parse_date(day)
    if day > now.date():
        raise ValidationError("不能核對未來的日期")
    is_late = day < now.date()
    if is_late:
        begin(conn, session, "unlock", now)
        late_reason = need(late_reason, "逾期補核對必須填寫原因")
    else:
        begin(conn, session, "review_sign", now)
    reauthenticate(conn, session, password)
    if is_reviewed(conn, day):
        raise ValidationError(f"{day.isoformat()} 已經核對過了")
    left = unresolved(conn, day)
    if left:
        raise ValidationError(f"還有 {len(left)} 堂課未處理（需補簽到、標記缺席、請假或取消）才能簽核")
    with transaction(conn):
        conn.execute("INSERT INTO daily_reviews(review_date, reviewed_by, reviewed_at, is_late, late_reason) "
                     "VALUES (?,?,?,?,?)", (day.isoformat(), session.user_id, clock.ts(now), int(is_late),
                                            late_reason))
        counts = {}
        for _, c in day_overview(conn, day):
            counts[c] = counts.get(c, 0) + 1
        audit.log(conn, session.user_id, "review.sign", "daily_review", None,
                  after={"date": day.isoformat(), "counts": counts, "late": is_late},
                  summary=(f"{day.isoformat()} 逾期未核對，由管理員補核對並解除唯讀（原因：{late_reason}）"
                           if is_late else None), now=now)
