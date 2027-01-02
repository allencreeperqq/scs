"""繳費與堂數計算。

規則（已與門市確認）：
- 繳 N 期（1–6）= 4N 堂，到期日 = 繳費日 + 30N 天，到期日當天仍可上課
- 到期日只能因「老師因素」經管理員以上核准而延長
- completed（已完成）與 absent（缺席未請假）都扣堂；leave、cancelled 不扣
- 同一學生有多筆繳費時，排課優先使用最早到期的那筆
- 體驗課（v1.1.0）：1 堂、30 天內有效，每個報名課程只能有一次；除了體驗課，繳費都以「期」計
- 退款（v1.1.8，見 enrollments.py）：最高管理員核准後，這筆繳費只算到已經用掉的堂數，剩下的不能再用
- 資料移植（v1.1.0）：導入系統時把舊系統的剩餘堂數與到期日手動輸入；v1.1.4 起任何帳號都可以；v1.1.5 起只要填原因（不必再輸入密碼），
  一定列入月報摘要與月報的「資料移植」表，不算當月收入
"""
from collections import defaultdict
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


def create_migration(conn, session, enrollment_id, lessons, valid_until, note, amount=0,
                     paid_on=None, now=None):
    """資料移植：把舊系統的「剩餘堂數」與「到期日」直接輸入成一筆繳費（不受一期 4 堂、30 天的限制）。

    任何帳號（v1.1.4 起）、一定要填移植原因（v1.1.5 起不必再輸入密碼）；列入月報摘要與月報的「資料移植」表。
    amount 是這些剩餘堂數對應的金額（用來計算上課消耗的金額），不算當月收入。
    """
    from ..auth import require
    now = begin(conn, session, "payment_create", now)
    require(session, "data_migration")
    note = need(note, "請填寫移植原因（例如：舊系統 2026/11 剩餘堂數）")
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
    if p["refunded_at"]:
        raise ValidationError("這筆繳費已經退款，不能沖銷")
    if conn.execute("SELECT 1 FROM refund_requests WHERE payment_id = ? AND status = 'pending'",
                    (payment_id,)).fetchone():
        raise ValidationError("這筆繳費有退款申請在等待核准，請先由最高管理員處理")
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


def balances(conn, today, where="1=1", params=()):
    """一次算出多筆繳費的堂數（固定 3 次查詢，不論幾筆）。where 是 payments p／enrollments e 的條件。

    回傳 [(student_id, Balance), ...]，依繳費日、id 排序。v1.1.4 起學生頁、月報、每日維護都用這個，
    不再每筆繳費各查 3 次（3 年資料的學生頁從 4.8 秒降到約 0.1 秒）。
    """
    today = clock.parse_date(today)
    base = f"FROM payments p JOIN enrollments e ON e.id = p.enrollment_id WHERE {where}"
    pays = conn.execute(f"SELECT p.id, p.lessons_total, p.base_valid_until, p.refunded_at, e.student_id {base} "
                        "ORDER BY p.paid_on, p.id", params).fetchall()
    if not pays:
        return []
    counts = defaultdict(dict)
    for pid, st, n in conn.execute(f"SELECT payment_id, status, COUNT(*) FROM lessons "
                                   f"WHERE payment_id IN (SELECT p.id {base}) GROUP BY payment_id, status", params):
        counts[pid][st] = n
    ext = dict(conn.execute(f"SELECT payment_id, SUM(days) FROM payment_extensions WHERE status = 'approved' "
                            f"AND payment_id IN (SELECT p.id {base}) GROUP BY payment_id", params).fetchall())
    out = []
    for p in pays:
        c = counts.get(p["id"], {})
        until = date.fromisoformat(p["base_valid_until"]) + timedelta(days=ext.get(p["id"]) or 0)
        consumed = sum(c.get(s, 0) for s in CONSUMING)
        out.append((p["student_id"], Balance(
            payment_id=p["id"], total=consumed if p["refunded_at"] else p["lessons_total"],   # 已退款：剩下的不能再用
            consumed=consumed,
            completed=c.get("completed", 0), absent=c.get("absent", 0),
            scheduled=c.get("scheduled", 0), valid_until=until, expired=today > until)))
    return out


def balance(conn, payment_id, today):
    found = balances(conn, today, "p.id = ?", (payment_id,))
    if not found:
        raise ValidationError("找不到繳費紀錄")
    return found[0][1]


def enrollment_payments(conn, enrollment_id, include_voided=False):
    sql = "SELECT id FROM payments WHERE enrollment_id = ?" + ("" if include_voided else " AND voided_at IS NULL")
    return [r[0] for r in conn.execute(sql + " ORDER BY paid_on, id", (enrollment_id,))]


def _summarize(bals):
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


def student_summaries(conn, today, student_ids=None):
    """多位學生的摘要 {student_id: 摘要}；student_ids=None 表示全部學生。沒有繳費的學生也會有（全部是 0）。"""
    if student_ids is None:
        bals = balances(conn, today, "p.voided_at IS NULL")
        ids = {r[0] for r in conn.execute("SELECT id FROM students")}
    else:
        ids = set(student_ids)
        bals = []
        chunk = sorted(ids)
        for i in range(0, len(chunk), 500):            # SQLite 參數上限
            part = chunk[i:i + 500]
            bals += balances(conn, today, f"p.voided_at IS NULL AND e.student_id IN ({','.join('?' * len(part))})",
                             part)
    by = defaultdict(list)
    for sid, b in bals:
        by[sid].append(b)
    return {sid: _summarize(by.get(sid, [])) for sid in ids}


_LIST_SQL = f"""
SELECT e.student_id,
       p.lessons_total - (SELECT COUNT(*) FROM lessons l WHERE l.payment_id = p.id
                          AND l.status IN ({','.join(f"'{s}'" for s in CONSUMING)})) AS remaining,
       date(p.base_valid_until, '+' || COALESCE((SELECT SUM(days) FROM payment_extensions x
            WHERE x.payment_id = p.id AND x.status = 'approved'), 0) || ' days') AS valid_until
FROM payments p JOIN enrollments e ON e.id = p.enrollment_id
WHERE p.voided_at IS NULL AND p.refunded_at IS NULL
  AND (p.base_valid_until >= ? OR EXISTS (SELECT 1 FROM payment_extensions x
                                          WHERE x.payment_id = p.id AND x.status = 'approved'))
"""


def list_balances(conn, today):
    """學生清單專用（v1.1.9）：{學生 id: (剩餘堂數, 最近到期日 ISO 字串)}；沒有有效堂數的學生不會出現。

    只算還沒到期的繳費，不必把歷年全部繳費讀進來。結果必須和 student_summaries() 相同（有測試比對）。
    """
    t, out = clock.parse_date(today).isoformat(), {}
    for sid, left, until in conn.execute(_LIST_SQL, (t,)):
        if left > 0 and until >= t:
            n, first = out.get(sid, (0, until))
            out[sid] = (n + left, min(first, until))
    return out


def student_summary(conn, student_id, today):
    """學生卡片顯示用：所有繳費合計。"""
    return student_summaries(conn, today, [student_id])[student_id]


def pick_payment_for(conn, enrollment_id, lesson_date):
    """排課時挑選要扣的繳費：仍有可排堂數、到期日不早於上課日，最早到期優先。

    v1.1.4：到期日相同時先用體驗課（例如同一天登記體驗課又繳了期數，原本會先扣期數、體驗課留著沒用）。
    """
    d = clock.parse_date(lesson_date)
    pays = {r["id"]: r for r in conn.execute("SELECT id, paid_on, kind FROM payments WHERE enrollment_id = ? "
                                              "AND voided_at IS NULL", (enrollment_id,))}
    candidates = []
    for _, b in balances(conn, d, "p.enrollment_id = ? AND p.voided_at IS NULL", (enrollment_id,)):
        p = pays[b.payment_id]
        if date.fromisoformat(p["paid_on"]) <= d <= b.valid_until and b.unscheduled > 0:
            candidates.append((b.valid_until, p["kind"] != "trial", b.payment_id))
    return min(candidates)[2] if candidates else None


MAX_LISTED = 6      # 原因裡最多列出幾堂已排的課


def why_no_credit(conn, enrollment_id, lesson_date, payment_id=None, batch=()):
    """這一天為什麼沒有堂數可以排（v1.1.10）：回傳 (原因清單, 可以申請延長的繳費 id 或 None)。

    payment_id：調課時只看原本那一筆繳費。batch：這次整批排課裡已經排進去的課堂 id（還沒存檔），不列成「已排的課」。
    """
    d = clock.parse_date(lesson_date)
    who = conn.execute("SELECT s.name FROM enrollments e JOIN students s ON s.id = e.student_id WHERE e.id = ?",
                       (enrollment_id,)).fetchone()[0]
    sql, params = "p.enrollment_id = ? AND p.voided_at IS NULL", (enrollment_id,)
    if payment_id is not None:
        sql, params = "p.id = ?", (payment_id,)
    info = {r["id"]: r for r in conn.execute(f"SELECT p.* FROM payments p WHERE {sql}", params)}
    if not info:
        return [f"{who} 的這門課還沒有繳費紀錄，請先到「學生」頁登記繳費"], None
    used_up, full, early, expired = [], [], [], []
    for _, b in balances(conn, d, sql, params):
        p = info[b.payment_id]
        left = b.total - b.consumed
        if left <= 0:
            used_up.append((b, p))
        elif left - b.scheduled <= 0:
            full.append((b, p, left))
        elif date.fromisoformat(p["paid_on"]) > d:
            early.append((b, p, left - b.scheduled))
        elif d > b.valid_until:
            expired.append((b, p, left - b.scheduled))
    out, extend = [], None
    if expired:                       # 只說最晚到期的那一筆；更早的早就作廢了，列出來只會混淆
        b, p, n = max(expired, key=lambda x: (x[0].valid_until, x[0].payment_id))
        out.append(f"超過到期日：{describe(p)}（{p['paid_on']} 繳費）還有 {n} 堂沒排，但到期日是 "
                   f"{b.valid_until.isoformat()}，{d.isoformat()} 晚了 {(d - b.valid_until).days} 天")
        extend = b.payment_id
    for b, p, n in early:
        out.append(f"上課日早於繳費日：{describe(p)}是 {p['paid_on']} 繳的，只能排那天以後的課")
    for b, p, left in full:
        rows = [r for r in conn.execute("SELECT id, lesson_date, start_time FROM lessons WHERE payment_id = ? AND "
                                        "status = 'scheduled' ORDER BY lesson_date, start_time", (b.payment_id,))]
        old = [f"{r['lesson_date'][5:].replace('-', '/')} {r['start_time']}" for r in rows if r["id"] not in batch]
        mine = len(rows) - len(old)
        text = f"堂數已排滿：{describe(p)}剩下的 {left} 堂都排好了"
        if old:
            text += f"（{'、'.join(old[:MAX_LISTED])}" + (f"…共 {len(old)} 堂" if len(old) > MAX_LISTED else "") + "）"
        if mine:
            text += f"，其中 {mine} 堂是這次要排的" if old else "（都是這次要排的）"
        if d > b.valid_until:
            text += f"；到期日是 {b.valid_until.isoformat()}，這天也已經超過"
        elif old:
            text += "；要改到這天，請點開其中一堂按「調整時間／教室」"
        out.append(text)
    if not out:
        b, p = max(used_up, key=lambda x: (x[0].valid_until, x[0].payment_id))
        if p["refunded_at"]:
            out.append(f"{who} 的這門課已經退款，沒有堂數可以用")
        else:
            out.append(f"堂數已用完：最近一筆繳費（{p['paid_on']}，{describe(p)}）已上 {b.completed} 堂、"
                       f"缺席扣 {b.absent} 堂，請先登記繳費")
    return out, extend


def log_expired_payments(conn, now=None):
    """每日維護：把剛到期、有作廢堂數的繳費寫入月度摘要（每筆只寫一次）。

    v1.1.4：只看「基本到期日已經過了」的繳費（延長只會讓到期日更晚，基本到期日還沒到的一定沒到期），
    而且一次算完，不再每 30 秒把所有在學繳費各重算一次。
    """
    now = now or clock.now()
    today = now.date()
    names = {r[0]: r[1] for r in conn.execute(
        "SELECT p.id, s.name FROM payments p JOIN enrollments e ON e.id = p.enrollment_id "
        "JOIN students s ON s.id = e.student_id WHERE p.expired_logged = 0 AND p.voided_at IS NULL "
        "AND p.base_valid_until < ?", (today.isoformat(),))}
    if not names:
        return 0
    logged = 0
    for _, b in balances(conn, today, "p.expired_logged = 0 AND p.voided_at IS NULL AND p.base_valid_until < ?",
                         (today.isoformat(),)):
        if not b.expired:
            continue
        with transaction(conn):
            conn.execute("UPDATE payments SET expired_logged = 1 WHERE id = ?", (b.payment_id,))
            if b.forfeited:
                audit.log(conn, None, "payment.expired", "payment", b.payment_id,
                          after={"forfeited": b.forfeited, "valid_until": b.valid_until.isoformat()},
                          summary=f"{names[b.payment_id]} 的繳費於 {b.valid_until.isoformat()} 到期，"
                                  f"作廢 {b.forfeited} 堂", now=now)
                logged += 1
    return logged
