"""報表資料（與 PDF 排版分離，方便測試）。

R0 月度摘要頁、R1 月報表、R2 老師週行程表。
"""
from calendar import monthrange
from collections import defaultdict
from datetime import date, timedelta

from .. import audit, clock
from ..services import payments
from ..services.lessons import STATUS_LABELS, lessons_between, slot_end, slots
from ..services.people import course_label


def _month_range(year, month):
    return date(year, month, 1), date(year, month, monthrange(year, month)[1])


# 月報不呈現最高管理員的操作：登記人等欄位顯示為「—」
def _name(col, alias):
    return f"CASE {alias}.role WHEN 'admin' THEN '{ROOT_MASK}' ELSE {alias}.{col} END"


ROOT_MASK = "—"


def _checks(conn, lesson_id):
    out = {}
    for r in conn.execute(f"SELECT a.party, a.checked_at, {_name('display_name', 'u')} AS display_name FROM attendance a "
                          "JOIN users u ON u.id = a.checked_by WHERE a.lesson_id = ? AND a.revoked_at IS NULL",
                          (lesson_id,)):
        out[r["party"]] = (r["checked_at"][11:16], r["display_name"])
    return out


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
    for r in rows:
        c = _checks(conn, r["id"])
        details.append({
            "date": r["lesson_date"], "time": f"{r['start_time']}–{slot_end(r['start_time'])}",
            "student": r["student"], "teacher": r["teacher"], "course": course_label(conn, r["course_type_id"]),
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
    for sid in sorted(student_ids, key=lambda i: conn.execute("SELECT name FROM students WHERE id = ?",
                                                                (i,)).fetchone()[0]):
        if sid in on_leave:
            continue
        name = conn.execute("SELECT name FROM students WHERE id = ?", (sid,)).fetchone()[0]
        month_rows = [d for d, r in zip(details, rows) if r["student_id"] == sid]
        s = payments.student_summary(conn, sid, as_of)
        remaining_of[sid] = s["remaining"]
        student_stats.append({
            "student": name,
            "completed": sum(d["status_code"] == "completed" for d in month_rows),
            "absent": sum(d["status_code"] == "absent" for d in month_rows),
            "leave": sum(d["status_code"] == "leave" for d in month_rows),
            "remaining": s["remaining"], "forfeited": s["forfeited"],
            "next_expiry": s["next_expiry"].isoformat() if s["next_expiry"] else "",
        })

    for d, r in zip(details, rows):
        if r["student_id"] not in remaining_of:
            remaining_of[r["student_id"]] = payments.student_summary(conn, r["student_id"], as_of)["remaining"]
        d["remaining"] = remaining_of[r["student_id"]]    # 該學生剩餘堂數（截至 as_of）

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
        "generated_at": clock.ts(now), "generated_by": generated_by,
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
    remaining = {}
    for r in lessons_between(conn, days[0], days[-1], teacher_id=teacher_id):
        if r["student_id"] not in remaining:
            remaining[r["student_id"]] = payments.student_summary(conn, r["student_id"], today)["remaining"]
        grid[r["lesson_date"]][r["start_time"]] = {
            "student": r["student"], "course": course_label(conn, r["course_type_id"]),
            "room": r["room"], "status": STATUS_LABELS[r["status"]], "remaining": remaining[r["student_id"]]}
    teacher = conn.execute("SELECT name FROM teachers WHERE id = ?", (teacher_id,)).fetchone()[0]
    return {"teacher": teacher, "days": [x.isoformat() for x in days], "slots": slots(conn), "grid": grid,
            "as_of": today.isoformat()}
