"""最高管理員的系統設定。"""
from datetime import datetime

from .. import audit
from ..config import SLOT_MINUTE
from ..db import set_setting, transaction
from ..errors import ValidationError
from ._base import begin


def set_slots(conn, session, first, last, now=None):
    now = begin(conn, session, "settings", now)
    try:
        f, l = datetime.strptime(first, "%H:%M"), datetime.strptime(last, "%H:%M")
    except ValueError:
        raise ValidationError("時間格式應為 HH:MM")
    if f.minute != SLOT_MINUTE or l.minute != SLOT_MINUTE or l < f:
        raise ValidationError("第一節與最後一節都必須是 30 分開始，且最後一節不能早於第一節")
    outside = _outside_new_hours(conn, first, last, now.date())
    if outside:
        raise ValidationError("以下未來的課堂／租借會落在新的營業時段外，請先調整或取消再修改時段：\n"
                              + "\n".join("・" + x for x in outside[:15])
                              + (f"\n…共 {len(outside)} 筆" if len(outside) > 15 else ""))
    with transaction(conn):
        set_setting(conn, "first_slot", first)
        set_setting(conn, "last_slot", last)
        audit.log(conn, session.user_id, "settings.slots", after={"first": first, "last": last},
                  summary=f"營業時段改為第一節 {first}、最後一節 {last}", now=now)


def _outside_new_hours(conn, first, last, today):
    from .rentals import covered_times
    out = []
    for r in conn.execute("SELECT l.lesson_date, l.start_time, s.name FROM lessons l JOIN enrollments e "
                          "ON e.id = l.enrollment_id JOIN students s ON s.id = e.student_id "
                          "WHERE l.status = 'scheduled' AND l.lesson_date >= ? AND (l.start_time < ? OR l.start_time > ?) "
                          "ORDER BY l.lesson_date, l.start_time", (today.isoformat(), first, last)):
        out.append(f"{r['lesson_date']} {r['start_time']} 課堂：{r['name']}")
    for r in conn.execute("SELECT rental_date, start_time, hours, renter_name FROM rentals WHERE status = 'booked' "
                          "AND rental_date >= ? ORDER BY rental_date, start_time", (today.isoformat(),)):
        if any(t < first or t > last for t in covered_times(r["start_time"], r["hours"])):
            out.append(f"{r['rental_date']} {r['start_time']}（{r['hours']} 小時）租借：{r['renter_name']}")
    return out


def recent_audit(conn, session, limit=500):
    from ..auth import require
    require(session, "audit_view")
    return conn.execute("SELECT a.*, u.display_name AS by_name FROM audit_logs a LEFT JOIN users u "
                        "ON u.id = a.user_id ORDER BY a.id DESC LIMIT ?", (limit,)).fetchall()


def list_users(conn, session):
    from ..auth import require
    require(session, "user_manage")
    return conn.execute("SELECT id, username, display_name, role, is_active, created_at FROM users ORDER BY id"
                        ).fetchall()


def expiring_soon(conn, today, days=14):
    """到期前 N 天內，剩餘堂數多於已排課數（可能會作廢）的繳費。

    v1.1.4：一次算完（原本每筆在學繳費各查 3 次，首頁每次重新整理都要跑一遍）。
    """
    from datetime import timedelta
    from . import payments
    where = ("s.archived_at IS NULL AND s.on_leave_at IS NULL AND p.expired_logged = 0 AND p.voided_at IS NULL")
    names = {r[0]: r[1] for r in conn.execute(
        "SELECT p.id, s.name FROM payments p JOIN enrollments e ON e.id = p.enrollment_id "
        f"JOIN students s ON s.id = e.student_id WHERE {where}")}
    out = []
    for _, b in payments.balances(conn, today, f"p.id IN (SELECT p.id FROM payments p JOIN enrollments e ON "
                                               f"e.id = p.enrollment_id JOIN students s ON s.id = e.student_id "
                                               f"WHERE {where})"):
        if not b.expired and b.valid_until <= today + timedelta(days=days) and b.unscheduled > 0:
            out.append({"student": names[b.payment_id], "valid_until": b.valid_until, "unscheduled": b.unscheduled})
    return sorted(out, key=lambda x: x["valid_until"])
