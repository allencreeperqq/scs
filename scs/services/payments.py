"""繳費與堂數計算。

規則（已與門市確認）：
- 繳 N 期（1–6）= 4N 堂，到期日 = 繳費日 + 30N 天，到期日當天仍可上課
- 到期日只能因「老師因素」經管理員以上核准而延長
- completed（已完成）與 absent（缺席未請假）都扣堂；leave、cancelled 不扣
- 同一學生有多筆繳費時，排課優先使用最早到期的那筆
- 體驗課（v1.1.0）：1 堂、30 天內有效，每個報名課程只能有一次；除了體驗課，繳費都以「期」計
- 資料移植（v1.1.0）：導入系統時把舊系統的剩餘堂數與到期日手動輸入；只有最高管理員、要重新輸入密碼，
  一定列入月報摘要與月報的「資料移植」表，不算當月收入
"""
from dataclasses import dataclass
from datetime import date, timedelta

from .. import audit, clock
from ..config import DAYS_PER_PERIOD, LESSONS_PER_PERIOD, MAX_PERIODS, MIGRATION_MAX_LESSONS, TRIAL_DAYS
from ..db import transaction
from ..errors import ValidationError
from ._base import begin, need, row_or_error
from .people import course_label

CONSUMING = ("completed", "absent")
KIND_LABELS = {"periods": "以期計", "trial": "體驗課", "migration": "資料移植"}


def describe(p):
    """繳費的簡短說明：「2 期」「體驗課」「資料移植 13 堂」。"""
    kind = p["kind"] if "kind" in p.keys() else "periods"
    if kind == "trial":
        return "體驗課"
    if kind == "migration":
        return f"資料移植 {p['lessons_total']} 堂"
    return f"{p['periods']} 期"


def base_valid_until(paid_on, periods):
    return clock.parse_date(paid_on) + timedelta(days=DAYS_PER_PERIOD * periods)


MAX_BACKDATE_DAYS = 400     # 補登過去的繳費最多往前 400 天（資料移植用）


def create_payment(conn, session, enrollment_id, periods, amount=0, paid_on=None, now=None, backdate_reason=None):
    """登記繳費。金額不可為負；繳費日不可是未來；補登過去日期必須填原因（列入月報摘要）。"""
    now = begin(conn, session, "payment_create", now)
    if not isinstance(periods, int) or not 1 <= periods <= MAX_PERIODS:
        raise ValidationError(f"期數必須是 1 到 {MAX_PERIODS} 期")
    if not isinstance(amount, int) or amount < 0:
        raise ValidationError("繳費金額不可以是負數")
    paid = clock.parse_date(paid_on) if paid_on else now.date()
    if paid > now.date():
        raise ValidationError("繳費日不可以是未來的日期（會讓到期日被往後延）")
    if paid < now.date():
        if (now.date() - paid).days > MAX_BACKDATE_DAYS:
            raise ValidationError(f"繳費日最多只能補登到 {MAX_BACKDATE_DAYS} 天前")
        backdate_reason = need(backdate_reason, "補登過去日期的繳費，必須填寫原因")
    en = row_or_error(conn, "SELECT e.*, s.name AS student FROM enrollments e JOIN students s "
                      "ON s.id = e.student_id WHERE e.id = ? AND e.is_active = 1",
                      (enrollment_id,), "找不到有效的報名資料")
    until = base_valid_until(paid, periods)
    total = periods * LESSONS_PER_PERIOD
    with transaction(conn):
        cur = conn.execute(
            "INSERT INTO payments(enrollment_id, paid_on, periods, lessons_total, base_valid_until, amount,"
            " received_by, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (enrollment_id, paid.isoformat(), periods, total, until.isoformat(), amount, session.user_id,
             clock.ts(now)))
        audit.log(conn, session.user_id, "payment.create", "payment", cur.lastrowid,
                  after={"periods": periods, "lessons": total, "amount": amount, "valid_until": until.isoformat()},
                  summary=f"{en['student']} 繳費 {periods} 期（{course_label(conn, en['course_type_id'])}，"
                          f"{total} 堂），到期日 {until.isoformat()}"
                          + (f"【補登 {paid.isoformat()}：{backdate_reason}】" if backdate_reason else ""), now=now)
    return cur.lastrowid


def _enrollment(conn, enrollment_id):
    return row_or_error(conn, "SELECT e.*, s.name AS student FROM enrollments e JOIN students s "
                        "ON s.id = e.student_id WHERE e.id = ? AND e.is_active = 1",
                        (enrollment_id,), "找不到有效的報名資料")


def create_trial(conn, session, enrollment_id, amount=0, now=None):
    """體驗課：1 堂、今天起 30 天內有效。同一個報名課程只能有一次體驗課。"""
    now = begin(conn, session, "payment_create", now)
    if not isinstance(amount, int) or amount < 0:
        raise ValidationError("繳費金額不可以是負數")
    en = _enrollment(conn, enrollment_id)
    if conn.execute("SELECT 1 FROM payments WHERE enrollment_id = ? AND kind = 'trial' AND voided_at IS NULL",
                    (enrollment_id,)).fetchone():
        raise ValidationError(f"{en['student']} 這個課程已經登記過體驗課，之後請以「期」繳費")
    paid = now.date()
    until = paid + timedelta(days=TRIAL_DAYS)
    with transaction(conn):
        cur = conn.execute(
            "INSERT INTO payments(enrollment_id, paid_on, periods, lessons_total, base_valid_until, amount,"
            " received_by, created_at, kind) VALUES (?,?,?,?,?,?,?,?,'trial')",
            (enrollment_id, paid.isoformat(), 1, 1, until.isoformat(), amount, session.user_id, clock.ts(now)))
        audit.log(conn, session.user_id, "payment.trial", "payment", cur.lastrowid,
                  after={"lessons": 1, "amount": amount, "valid_until": until.isoformat()},
                  summary=f"{en['student']} 登記體驗課（{course_label(conn, en['course_type_id'])}，1 堂，"
                          f"NT${amount:,}），到期日 {until.isoformat()}", now=now)
    return cur.lastrowid


def create_migration(conn, session, enrollment_id, lessons, valid_until, password, note, amount=0,
                     paid_on=None, now=None):
    """資料移植：把舊系統的「剩餘堂數」與「到期日」直接輸入成一筆繳費（不受一期 4 堂、30 天的限制）。

    只有最高管理員、要重新輸入密碼、一定要寫說明；列入月報摘要與月報的「資料移植」表。
    amount 是這些剩餘堂數對應的金額（用來計算上課消耗的金額），不算當月收入。
    """
    from ..auth import reauthenticate, require
    now = begin(conn, session, "payment_create", now)
    require(session, "data_migration")
    reauthenticate(conn, session, password)
    note = need(note, "請填寫移植說明（例如：舊系統 2026/11 剩餘堂數）")
    if not isinstance(lessons, int) or not 1 <= lessons <= MIGRATION_MAX_LESSONS:
        raise ValidationError(f"剩餘堂數必須是 1 到 {MIGRATION_MAX_LESSONS} 堂")
    if not isinstance(amount, int) or amount < 0:
        raise ValidationError("金額不可以是負數")
    until = clock.parse_date(valid_until)
    if until < now.date():
        raise ValidationError("到期日已經過了：已到期的堂數不需要移植")
    if until > now.date() + timedelta(days=3 * 366):
        raise ValidationError("到期日太遠了（最多 3 年後），請確認有沒有打錯")
    paid = clock.parse_date(paid_on) if paid_on else now.date()
    if paid > now.date():
        raise ValidationError("原繳費日不可以是未來的日期")
    en = _enrollment(conn, enrollment_id)
    with transaction(conn):
        cur = conn.execute(
            "INSERT INTO payments(enrollment_id, paid_on, periods, lessons_total, base_valid_until, amount,"
            " received_by, created_at, kind, note) VALUES (?,?,?,?,?,?,?,?,'migration',?)",
            (enrollment_id, paid.isoformat(), 1, lessons, until.isoformat(), amount, session.user_id,
             clock.ts(now), note))
        audit.log(conn, session.user_id, "payment.migrate", "payment", cur.lastrowid,
                  after={"lessons": lessons, "valid_until": until.isoformat(), "amount": amount,
                         "paid_on": paid.isoformat(), "note": note},
                  summary=f"【資料移植】{en['student']}（{course_label(conn, en['course_type_id'])}）"
                          f"手動輸入剩餘 {lessons} 堂，到期日 {until.isoformat()}，金額 NT${amount:,}（{note}）",
                  now=now)
    return cur.lastrowid


def void_payment(conn, session, payment_id, reason, password, now=None):
    """沖銷輸入錯誤的繳費：管理員以上、重新輸入密碼。紀錄保留但不再計入堂數，列入月報摘要。

    這筆繳費若已經排了課（未取消），要先把課取消或調整，才能沖銷。
    """
    from ..auth import reauthenticate
    now = begin(conn, session, "payment_void", now)
    reauthenticate(conn, session, password)
    reason = need(reason, "請填寫沖銷原因")
    p = row_or_error(conn, "SELECT p.*, s.name AS student FROM payments p JOIN enrollments e ON e.id = p.enrollment_id "
                     "JOIN students s ON s.id = e.student_id WHERE p.id = ?", (payment_id,), "找不到繳費紀錄")
    if p["voided_at"]:
        raise ValidationError("這筆繳費已經沖銷過了")
    used = conn.execute("SELECT COUNT(*) FROM lessons WHERE payment_id = ? AND status != 'cancelled'",
                        (payment_id,)).fetchone()[0]
    if used:
        raise ValidationError(f"這筆繳費已經用在 {used} 堂課，請先取消或調整那些課堂再沖銷")
    with transaction(conn):
        conn.execute("UPDATE payments SET voided_at = ?, voided_by = ?, void_reason = ? WHERE id = ?",
                     (clock.ts(now), session.user_id, reason, payment_id))
        audit.log(conn, session.user_id, "payment.void", "payment", payment_id,
                  before={"periods": p["periods"], "amount": p["amount"], "paid_on": p["paid_on"]},
                  after={"reason": reason},
                  summary=f"沖銷繳費：{p['student']} {p['paid_on']} {describe(p)} NT${p['amount']:,}（{reason}）",
                  now=now)


def valid_until(conn, payment_id):
    p = conn.execute("SELECT base_valid_until FROM payments WHERE id = ?", (payment_id,)).fetchone()
    extra = conn.execute("SELECT COALESCE(SUM(days), 0) FROM payment_extensions "
                         "WHERE payment_id = ? AND status = 'approved'", (payment_id,)).fetchone()[0]
    return date.fromisoformat(p["base_valid_until"]) + timedelta(days=extra)


@dataclass(frozen=True)
class Balance:
    payment_id: int
    total: int
    consumed: int      # 已扣堂（完成 + 缺席）
    completed: int
    absent: int
    scheduled: int     # 已排定尚未發生
    valid_until: date
    expired: bool

    @property
    def remaining(self):
        """剩餘堂數（未作廢）。"""
        return 0 if self.expired else self.total - self.consumed

    @property
    def forfeited(self):
        return self.total - self.consumed if self.expired else 0

    @property
    def unscheduled(self):
        """還可以再排的堂數。"""
        return max(0, self.remaining - self.scheduled)


def balance(conn, payment_id, today):
    p = conn.execute("SELECT * FROM payments WHERE id = ?", (payment_id,)).fetchone()
    counts = dict(conn.execute("SELECT status, COUNT(*) FROM lessons WHERE payment_id = ? GROUP BY status",
                               (payment_id,)).fetchall())
    until = valid_until(conn, payment_id)
    return Balance(
        payment_id=payment_id, total=p["lessons_total"],
        consumed=sum(counts.get(s, 0) for s in CONSUMING),
        completed=counts.get("completed", 0), absent=counts.get("absent", 0),
        scheduled=counts.get("scheduled", 0), valid_until=until, expired=clock.parse_date(today) > until)


def enrollment_payments(conn, enrollment_id, include_voided=False):
    sql = "SELECT id FROM payments WHERE enrollment_id = ?" + ("" if include_voided else " AND voided_at IS NULL")
    return [r[0] for r in conn.execute(sql + " ORDER BY paid_on, id", (enrollment_id,))]


def student_summary(conn, student_id, today):
    """學生卡片顯示用：所有繳費合計。"""
    rows = conn.execute("SELECT p.id FROM payments p JOIN enrollments e ON e.id = p.enrollment_id "
                        "WHERE e.student_id = ? AND p.voided_at IS NULL", (student_id,)).fetchall()
    bals = [balance(conn, r[0], today) for r in rows]
    active = [b for b in bals if not b.expired]
    return {
        "paid_lessons": sum(b.total for b in bals),
        "completed": sum(b.completed for b in bals),
        "absent": sum(b.absent for b in bals),
        "forfeited": sum(b.forfeited for b in bals),
        "remaining": sum(b.remaining for b in bals),
        "scheduled": sum(b.scheduled for b in active),
        "next_expiry": min((b.valid_until for b in active if b.remaining), default=None),
    }


def pick_payment_for(conn, enrollment_id, lesson_date):
    """排課時挑選要扣的繳費：仍有可排堂數、到期日不早於上課日，最早到期優先。"""
    d = clock.parse_date(lesson_date)
    candidates = []
    for pid in enrollment_payments(conn, enrollment_id):
        p = conn.execute("SELECT paid_on FROM payments WHERE id = ?", (pid,)).fetchone()
        b = balance(conn, pid, d)
        if date.fromisoformat(p["paid_on"]) <= d <= b.valid_until and b.unscheduled > 0:
            candidates.append((b.valid_until, pid))
    return min(candidates)[1] if candidates else None


def log_expired_payments(conn, now=None):
    """每日維護：把剛到期、有作廢堂數的繳費寫入月度摘要（每筆只寫一次）。"""
    now = now or clock.now()
    today = now.date()
    rows = conn.execute("SELECT p.id, s.name, p.enrollment_id FROM payments p "
                        "JOIN enrollments e ON e.id = p.enrollment_id JOIN students s ON s.id = e.student_id "
                        "WHERE p.expired_logged = 0 AND p.voided_at IS NULL").fetchall()
    logged = 0
    for r in rows:
        b = balance(conn, r["id"], today)
        if not b.expired:
            continue
        with transaction(conn):
            conn.execute("UPDATE payments SET expired_logged = 1 WHERE id = ?", (r["id"],))
            if b.forfeited:
                audit.log(conn, None, "payment.expired", "payment", r["id"],
                          after={"forfeited": b.forfeited, "valid_until": b.valid_until.isoformat()},
                          summary=f"{r['name']} 的繳費於 {b.valid_until.isoformat()} 到期，"
                                  f"作廢 {b.forfeited} 堂", now=now)
                logged += 1
    return logged
