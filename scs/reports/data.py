"""報表資料（與 PDF 排版分離，方便測試）。

R0 月度摘要頁、R1 月報表、R2 老師週行程表。
"""
from calendar import monthrange
from collections import defaultdict
from datetime import date, timedelta

from .. import audit, clock
from ..services import payments
from ..services.lessons import STATUS_LABELS, lessons_between, slot_end, slots
from ..services.people import course_label, course_name


def _store(conn):
    """已授權的門市名稱（印在報表最上面）。"""
    from ..license import store_name
    return store_name(conn)


def _month_range(year, month):
    return date(year, month, 1), date(year, month, monthrange(year, month)[1])


# 月報上的登記人、簽到人等：v1.1.5 起最高管理員也照實列出（加註「（最高管理員）」），原本顯示為「—」
def _name(col, alias):
    assert col == "display_name"
    return audit.who_sql(alias)


def _checks_for(conn, lesson_ids):
    """多堂課的簽到 {lesson_id: {party: (時間, 簽到人)}}，一次查完（v1.1.4，原本每堂課查一次）。"""
    out = defaultdict(dict)
    ids = list(lesson_ids)
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        for r in conn.execute(f"SELECT a.lesson_id, a.party, a.checked_at, {_name('display_name', 'u')} AS display_name "
                              "FROM attendance a JOIN users u ON u.id = a.checked_by "
                              f"WHERE a.lesson_id IN ({','.join('?' * len(part))}) AND a.revoked_at IS NULL", part):
            out[r["lesson_id"]][r["party"]] = (r["checked_at"][11:16], r["display_name"])
    return out


def _course_labels(conn):
    """課程名稱對照表 {course_type_id: 名稱}。"""
    return {r[0]: course_name(r[1], r[2]) for r in conn.execute(
        "SELECT c.id, i.name, c.level FROM course_types c JOIN instruments i ON i.id = c.instrument_id")}


def monthly_report(conn, year, month, teacher_id=None, student_id=None, generated_by=None, now=None,
                   student_scope="lessons"):
    """student_scope：lessons = 學生堂數只列本月有排課的學生；all = 列出全部在學學生（含本月沒排課）。

    標記「休」的學生不列入學生堂數。
    """
    now = now or clock.now()
    start, end = _month_range(year, month)
    rows = lessons_between(conn, start, end, teacher_id=teacher_id, student_id=student_id, include_cancelled=True)

    details = []
    teacher_stats = defaultdict(lambda: {"completed": 0, "student_absent": 0, "leave": 0})
    student_ids = set()
    checks = _checks_for(conn, [r["id"] for r in rows])
    labels = _course_labels(conn)
    for r in rows:
        c = checks.get(r["id"], {})
        details.append({
            "date": r["lesson_date"], "time": f"{r['start_time']}–{slot_end(r['start_time'])}",
            "student": r["student"], "teacher": r["teacher"], "course": labels.get(r["course_type_id"], ""),
            "room": r["room"],
            "student_check": c.get("student"), "teacher_check": c.get("teacher"),
            "status": STATUS_LABELS[r["status"]], "status_code": r["status"], "note": r["status_note"] or "",
            "makeup_of": r["makeup_of"],
        })
        ts = teacher_stats[r["teacher"]]
        if r["status"] == "completed":
            ts["completed"] += 1          # 薪資依據：只計已完成
        elif r["status"] == "absent":
            ts["student_absent"] += 1     # 不計薪
        elif r["status"] == "leave":
            ts["leave"] += 1
        student_ids.add(r["student_id"])

    # 學生堂數（以月底或今天較早者計算）
    as_of = min(end, now.date())
    student_stats = []
    remaining_of = {}
    if student_scope == "all" and not teacher_id and not student_id:
        student_ids |= {r[0] for r in conn.execute("SELECT id FROM students WHERE archived_at IS NULL")}
    on_leave = {r[0] for r in conn.execute("SELECT id FROM students WHERE on_leave_at IS NOT NULL")}
    names = {r[0]: r[1] for r in conn.execute("SELECT id, name FROM students")}
    summaries = payments.student_summaries(conn, as_of, student_ids | {r["student_id"] for r in rows})
    by_student = defaultdict(list)
    for d, r in zip(details, rows):
        by_student[r["student_id"]].append(d["status_code"])
    for sid in sorted(student_ids, key=lambda i: names[i]):
        if sid in on_leave:
            continue
        codes = by_student.get(sid, [])
        s = summaries[sid]
        remaining_of[sid] = s["remaining"]
        student_stats.append({
            "student": names[sid],
            "completed": codes.count("completed"),
            "absent": codes.count("absent"),
            "leave": codes.count("leave"),
            "remaining": s["remaining"], "forfeited": s["forfeited"],
            "next_expiry": s["next_expiry"].isoformat() if s["next_expiry"] else "",
        })

    for d, r in zip(details, rows):
        d["remaining"] = summaries[r["student_id"]]["remaining"]    # 該學生剩餘堂數（截至 as_of）

    from ..services.rentals import ATTENDED_LABELS, rentals_between
    rental_rows = [] if (teacher_id or student_id) else rentals_between(conn, start, end, include_cancelled=True)
    rentals = [{"date": x["rental_date"], "time": f"{x['start_time']}–{_rental_end(x)}", "hours": x["hours"],
                "room": x["room"], "renter": x["renter_name"], "phone": x["renter_phone"],
                "status": "已取消" if x["status"] == "cancelled" else ATTENDED_LABELS[x["attended"]],
                "status_code": "cancelled" if x["status"] == "cancelled" else
                {None: "unknown", 1: "attended", 0: "no_show"}[x["attended"]],
                "note": x["cancel_reason"] or x["note"] or ""} for x in rental_rows]
    rental_totals = {k: sum(r["status_code"] == k for r in rentals)
                     for k in ("attended", "no_show", "unknown", "cancelled")}
    rental_totals["hours"] = sum(r["hours"] for r in rentals if r["status_code"] == "attended")

    leaves = conn.execute(
        "SELECT lr.*, l.lesson_date, l.start_time, s.name AS student, t.name AS teacher, "
        f"{_name('display_name', 'u')} AS by_name, "
        "(SELECT m.lesson_date || ' ' || m.start_time FROM lessons m WHERE m.makeup_of = l.id "
        " AND m.status != 'cancelled') AS makeup "
        "FROM leave_requests lr JOIN lessons l ON l.id = lr.lesson_id JOIN enrollments e ON e.id = l.enrollment_id "
        "JOIN students s ON s.id = e.student_id JOIN teachers t ON t.id = l.teacher_id "
        "JOIN users u ON u.id = lr.created_by WHERE l.lesson_date BETWEEN ? AND ? "
        + ("AND l.teacher_id = ? " if teacher_id else "") + ("AND s.id = ? " if student_id else "")
        + "ORDER BY l.lesson_date, l.start_time",
        [start.isoformat(), end.isoformat()] + [x for x in (teacher_id, student_id) if x]).fetchall()

    extensions = conn.execute(
        f"SELECT x.*, s.name AS student, {_name('display_name', 'ru')} AS requested_name, "
        f"{_name('display_name', 'du')} AS decided_name "
        "FROM payment_extensions x JOIN payments p ON p.id = x.payment_id "
        "JOIN enrollments e ON e.id = p.enrollment_id JOIN students s ON s.id = e.student_id "
        "JOIN users ru ON ru.id = x.requested_by LEFT JOIN users du ON du.id = x.decided_by "
        "WHERE x.requested_at BETWEEN ? AND ? ORDER BY x.id",
        (start.isoformat(), end.isoformat() + " 23:59:59")).fetchall()

    reviews = {r["review_date"]: r for r in conn.execute(
        "SELECT * FROM daily_reviews WHERE review_date BETWEEN ? AND ?", (start.isoformat(), end.isoformat()))}
    lesson_days = sorted({r["lesson_date"] for r in rows if r["status"] != "cancelled"})
    review_issues = [{"date": d, "state": ("未核對" if d not in reviews else
                                           "豁免（公休／停電）" if reviews[d]["exempt_reason"] else "逾期補核對"),
                      "reason": (reviews[d]["exempt_reason"] or reviews[d]["late_reason"]) if d in reviews else ""}
                     for d in sorted(set(lesson_days) | {d for d, r in reviews.items() if r["exempt_reason"]})
                     if d < now.date().isoformat()
                     and (d not in reviews or reviews[d]["is_late"] or reviews[d]["exempt_reason"])]

    return {
        "year": year, "month": month,
        "summary_events": [dict(r) for r in audit.monthly_summary(conn, year, month)],
        "totals": {k: sum(d["status_code"] == k for d in details)
                   for k in ("completed", "absent", "leave", "cancelled", "scheduled")},
        "details": details,
        "teacher_stats": dict(teacher_stats),
        "student_stats": student_stats,
        "leaves": [dict(r) for r in leaves],
        "extensions": [dict(r) for r in extensions],
        "review_issues": review_issues,
        "as_of": as_of.isoformat(),
        "student_scope": student_scope,
        "on_leave_count": len(on_leave),
        "rentals": rentals, "rental_totals": rental_totals,
        "overview": None if (teacher_id or student_id) else store_overview(conn, year, month, now),
        "generated_at": clock.ts(now), "generated_by": generated_by, "store": _store(conn),
        "audit_chain_ok": audit.verify_chain(conn) is None,
        "audit_fingerprint": audit.fingerprint(conn),
    }


def _rental_end(x):
    from ..services.rentals import end_time
    return end_time(x["start_time"], x["hours"])


def teacher_week(conn, teacher_id, any_day, today=None):
    """R2：老師一週行程（週一到週日 × 時段）。"""
    d = clock.parse_date(any_day)
    monday = d - timedelta(days=d.weekday())
    days = [monday + timedelta(days=i) for i in range(7)]
    grid = {day.isoformat(): {} for day in days}
    today = today or clock.now().date()
    rows = lessons_between(conn, days[0], days[-1], teacher_id=teacher_id)
    summaries = payments.student_summaries(conn, today, {r["student_id"] for r in rows})
    labels = _course_labels(conn)
    for r in rows:
        grid[r["lesson_date"]][r["start_time"]] = {
            "student": r["student"], "course": labels.get(r["course_type_id"], ""),
            "room": r["room"], "status": STATUS_LABELS[r["status"]],
            "remaining": summaries[r["student_id"]]["remaining"]}
    teacher = conn.execute("SELECT name FROM teachers WHERE id = ?", (teacher_id,)).fetchone()[0]
    return {"teacher": teacher, "days": [x.isoformat() for x in days], "slots": slots(conn), "grid": grid,
            "as_of": today.isoformat(), "store": _store(conn)}


# ---------- 全店總覽與查帳 ----------

DEVIATION = 0.25          # 每期金額和同類繳費的中位數差超過 25% → 標示異常
DUP_DAYS = 3              # 同一課程 3 天內重複繳費 → 標示
AFTER_HOURS_MIN = 60      # 營業時段前後 60 分鐘外登記 → 標示
MIN_SAMPLES = 5           # 同類繳費至少要有 5 筆可比較，才拿來當參考價


def _median(values):
    v = sorted(values)
    if not v:
        return None
    n = len(v)
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


def _without(values, x):
    v = list(values)
    if x in v:
        v.remove(x)
    return v


def store_overview(conn, year, month, now=None):
    """整間門市的總資料：上了幾堂課、收了多少錢、消耗多少、預收餘額，以及金額怪異的繳費（查帳用）。"""
    from ..services.payments import CONSUMING, describe
    now = now or clock.now()
    start, end = _month_range(year, month)
    as_of = min(end, now.date())
    s, e = start.isoformat(), end.isoformat()

    pays = {r["id"]: r for r in conn.execute(
        "SELECT p.*, e.course_type_id, s.name AS student, "
        f"{_name('display_name', 'u')} AS by_name FROM payments p "
        "JOIN enrollments e ON e.id = p.enrollment_id JOIN students s ON s.id = e.student_id "
        "JOIN users u ON u.id = p.received_by")}

    def unit(pid):
        p = pays.get(pid)
        return p["amount"] / p["lessons_total"] if p and p["lessons_total"] else 0

    labels = {}

    def label(ct):
        if ct not in labels:
            labels[ct] = course_label(conn, ct)
        return labels[ct]

    # 本月課堂
    counts = defaultdict(int)
    by_course = defaultdict(lambda: {"completed": 0, "absent": 0, "value": 0.0})
    by_teacher = defaultdict(lambda: {"completed": 0, "value": 0.0})
    for r in conn.execute("SELECT l.status, l.payment_id, t.name AS teacher, e.course_type_id FROM lessons l "
                          "JOIN enrollments e ON e.id = l.enrollment_id JOIN teachers t ON t.id = l.teacher_id "
                          "WHERE l.lesson_date BETWEEN ? AND ?", (s, e)):
        counts[r["status"]] += 1
        if r["status"] in CONSUMING:
            c = by_course[label(r["course_type_id"])]
            c[r["status"]] += 1
            c["value"] += unit(r["payment_id"])
        if r["status"] == "completed":
            by_teacher[r["teacher"]]["completed"] += 1
            by_teacher[r["teacher"]]["value"] += unit(r["payment_id"])
    consumed_value = sum(c["value"] for c in by_course.values())

    # 收款、沖銷
    # 資料移植不是當月收入（舊系統已經收過），另外列在「資料移植」表
    received = [p for p in pays.values() if s <= p["paid_on"] <= e and not p["voided_at"] and p["kind"] != "migration"]
    voided = [p for p in pays.values() if p["voided_at"] and s <= p["voided_at"][:10] <= e]
    by_periods = defaultdict(lambda: {"count": 0, "amount": 0})
    trials = {"count": 0, "amount": 0}
    for p in received:
        if p["kind"] == "trial":
            trials["count"] += 1
            trials["amount"] += p["amount"]
            continue
        by_periods[p["periods"]]["count"] += 1
        by_periods[p["periods"]]["amount"] += p["amount"]
    migrations = [{"created_at": p["created_at"][:16], "student": p["student"], "course": label(p["course_type_id"]),
                   "lessons": p["lessons_total"], "valid_until": p["base_valid_until"], "amount": p["amount"],
                   "paid_on": p["paid_on"], "note": p["note"] or "", "by": p["by_name"], "voided": bool(p["voided_at"])}
                  for p in sorted(pays.values(), key=lambda x: x["id"])
                  if p["kind"] == "migration" and s <= p["created_at"][:10] <= e]

    # 退款（v1.1.8）：列在核准的那個月，原本收款月份的數字不變
    refunds = [{"requested_at": r["requested_at"][:16], "decided_at": (r["decided_at"] or "")[:16],
                "student": pays[r["payment_id"]]["student"], "course": label(pays[r["payment_id"]]["course_type_id"]),
                "paid_on": pays[r["payment_id"]]["paid_on"], "paid": pays[r["payment_id"]]["amount"],
                "amount": r["amount"], "reason": r["reason"], "status": r["status"],
                "requested_by": r["requested_name"], "decided_by": r["decided_name"] or ""}
               for r in conn.execute(
                   f"SELECT x.*, {_name('display_name', 'ru')} AS requested_name, "
                   f"{_name('display_name', 'du')} AS decided_name FROM refund_requests x "
                   "JOIN users ru ON ru.id = x.requested_by LEFT JOIN users du ON du.id = x.decided_by "
                   "WHERE COALESCE(x.decided_at, x.requested_at) BETWEEN ? AND ? ORDER BY x.id", (s, e + " 23:59:59"))]
    refunded = [r for r in refunds if r["status"] == "approved"]

    # 到期作廢、預收款餘額（尚未上課的已收款）
    consumed = dict(conn.execute(
        f"SELECT payment_id, COUNT(*) FROM lessons WHERE status IN ({','.join('?' * len(CONSUMING))}) "
        "AND lesson_date <= ? GROUP BY payment_id", (*CONSUMING, as_of.isoformat())).fetchall())
    ext = dict(conn.execute("SELECT payment_id, SUM(days) FROM payment_extensions WHERE status = 'approved' "
                            "GROUP BY payment_id").fetchall())
    forfeited = {"lessons": 0, "value": 0.0}
    prepaid = {"lessons": 0, "value": 0.0, "payments": 0}
    for pid, p in pays.items():
        if p["voided_at"] or p["paid_on"] > as_of.isoformat():
            continue
        if p["refunded_at"] and p["refunded_at"][:10] <= as_of.isoformat():      # 已退款：不再是預收款，也不算作廢
            continue
        until = date.fromisoformat(p["base_valid_until"]) + timedelta(days=ext.get(pid, 0))
        left = max(0, p["lessons_total"] - consumed.get(pid, 0))
        if not left:
            continue
        lost_on = until + timedelta(days=1)          # 到期日當天仍可上課，隔天才作廢
        if start <= lost_on <= as_of:
            forfeited["lessons"] += left
            forfeited["value"] += left * unit(pid)
        elif lost_on > as_of:
            prepaid["lessons"] += left
            prepaid["value"] += left * unit(pid)
            prepaid["payments"] += 1

    # 金額異常
    per_period = [(p["course_type_id"], p["periods"], p["amount"] / p["periods"])
                  for p in pays.values() if not p["voided_at"] and p["amount"] > 0 and p["kind"] == "periods"]
    groups = defaultdict(list)
    for ct, n, v in per_period:
        groups[(ct, n)].append(v)
        groups[(ct,)].append(v)
        groups[()].append(v)
    sl = slots(conn)
    open_min = int(sl[0][:2]) * 60 + int(sl[0][3:]) - AFTER_HOURS_MIN if sl else 0
    end_t = slot_end(sl[-1]) if sl else "23:59"
    close_min = int(end_t[:2]) * 60 + int(end_t[3:]) + AFTER_HOURS_MIN

    def reasons_for(p):
        """回傳 (金額怪異的原因, 登記方式需留意的原因)。"""
        money, out = [], []
        if p["voided_at"]:
            out.append(f"已沖銷（{p['void_reason']}）")
        if p["kind"] != "periods":           # 體驗課（可能免費）、資料移植（另有專表）不做金額比對
            pass
        elif p["amount"] == 0:
            money.append("金額為 0")
        elif not p["voided_at"]:
            mine = p["amount"] / p["periods"]
            for key, what in (((p["course_type_id"], p["periods"]), f"同課程繳 {p['periods']} 期"),
                              ((p["course_type_id"],), "同課程"), ((), "全店")):
                ref = _median(_without(groups[key], mine))
                if ref is not None and len(groups[key]) - 1 >= MIN_SAMPLES:
                    diff = (mine - ref) / ref
                    if abs(diff) > DEVIATION:
                        money.append(f"每期 NT${mine:,.0f}，{what}一般約 NT${ref:,.0f}"
                                   f"（{'高' if diff > 0 else '低'} {abs(diff):.0%}）")
                    break
            if p["amount"] % 10:
                money.append("金額尾數不是整十（可能打錯）")
        created = p["created_at"]
        late = (date.fromisoformat(created[:10]) - date.fromisoformat(p["paid_on"])).days
        if late > 0 and p["kind"] != "migration":
            out.append(f"補登 {late} 天前的繳費")
        hm = int(created[11:13]) * 60 + int(created[14:16])
        if hm < open_min or hm > close_min:
            out.append(f"非營業時間登記（{created[11:16]}）")
        dup = [q for q in by_enr[p["enrollment_id"]] if q["id"] != p["id"] and p["kind"] == q["kind"] == "periods"
               and not q["voided_at"] and not p["voided_at"]
               and abs((date.fromisoformat(q["paid_on"]) - date.fromisoformat(p["paid_on"])).days) <= DUP_DAYS]
        if dup:
            money.append(f"{DUP_DAYS} 天內同一課程重複繳費（另一筆 {dup[0]['paid_on']} NT${dup[0]['amount']:,}）")
        return money, out

    by_enr = defaultdict(list)
    for q in pays.values():
        by_enr[q["enrollment_id"]].append(q)
    relevant = [p for p in pays.values()
                if s <= p["paid_on"] <= e or s <= p["created_at"][:10] <= e
                or (p["voided_at"] and s <= p["voided_at"][:10] <= e)]
    anomalies = []
    for p in sorted(relevant, key=lambda x: (x["paid_on"], x["id"])):
        money, other = reasons_for(p)
        if money or other:
            anomalies.append({"id": p["id"], "paid_on": p["paid_on"], "created_at": p["created_at"][:16],
                              "student": p["student"], "course": label(p["course_type_id"]),
                              "periods": describe(p), "amount": p["amount"], "by": p["by_name"],
                              "voided": bool(p["voided_at"]), "money": bool(money), "reasons": money + other})

    return {
        "as_of": as_of.isoformat(),
        "lessons": {k: counts.get(k, 0) for k in ("completed", "absent", "leave", "cancelled", "scheduled")},
        "by_course": {k: dict(v, value=round(v["value"])) for k, v in sorted(by_course.items())},
        "by_teacher": {k: dict(v, value=round(v["value"])) for k, v in sorted(by_teacher.items())},
        "consumed_value": round(consumed_value),
        "received": {"count": len(received), "amount": sum(p["amount"] for p in received)},
        "by_periods": {k: by_periods[k] for k in sorted(by_periods)},
        "trials": trials,
        "migrations": migrations,
        "refunds": refunds,
        "refunded": {"count": len(refunded), "amount": sum(r["amount"] for r in refunded)},
        "voided": {"count": len(voided), "amount": sum(p["amount"] for p in voided)},
        "forfeited": {"lessons": forfeited["lessons"], "value": round(forfeited["value"])},
        "prepaid": {"lessons": prepaid["lessons"], "value": round(prepaid["value"]), "payments": prepaid["payments"]},
        "anomalies": anomalies,
    }
