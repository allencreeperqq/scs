"""練團室租借：登記租借者姓名、電話，時段不可與課堂或其他租借重疊；事後勾選是否有來練。"""
import re

from .. import audit, clock
from ..db import transaction
from ..errors import ConflictError, ValidationError
from ._base import begin, need, row_or_error

ATTENDED_LABELS = {None: "尚未確認", 1: "有來練", 0: "沒來"}


def band_rooms(conn):
    return conn.execute("SELECT * FROM rooms WHERE is_active = 1 AND kind = 'band' ORDER BY name").fetchall()


def rental_slots(conn, start_time, hours):
    """租借占用的時段清單；超出營業時段時丟出錯誤。"""
    from .lessons import slots
    sl = slots(conn)
    if start_time not in sl:
        raise ValidationError(f"{start_time} 不是可租借的時段（每段從 30 分開始）")
    i = sl.index(start_time)
    if not isinstance(hours, int) or hours < 1 or i + hours > len(sl):
        raise ValidationError(f"租借時數超出營業時段（最晚到 {sl[-1]} 開始的那一段）")
    return sl[i:i + hours]


def end_time(start_time, hours):
    h, m = map(int, start_time.split(":"))
    return f"{h + hours:02d}:{m:02d}"


def covered_times(start_time, hours):
    """租借占用的每個整點時段（用「開始時間＋時數」換算，不依賴營業時段表，改營業時段也不會漏算）。"""
    h, m = map(int, start_time.split(":"))
    return [f"{h + k:02d}:{m:02d}" for k in range(hours)]


def booked_slots(conn, room_id, day, ignore_rental_id=None):
    """某教室某天已被租借占用的時段 → 租借。"""
    out = {}
    for r in conn.execute("SELECT * FROM rentals WHERE room_id = ? AND rental_date = ? AND status = 'booked' "
                          "AND id != ?", (room_id, clock.parse_date(day).isoformat(), ignore_rental_id or -1)):
        for s in covered_times(r["start_time"], r["hours"]):
            out[s] = r
    return out


def rental_conflicts(conn, room_id, day, start_time, hours, ignore_rental_id=None):
    room = conn.execute("SELECT * FROM rooms WHERE id = ?", (room_id,)).fetchone()
    if room is None or not room["is_active"]:
        return ["教室不存在或已停用"]
    if room["kind"] != "band":
        return [f"{room['name']} 不是練團室，不能租借（可在系統管理 → 教室與時段設為練團室）"]
    d = clock.parse_date(day).isoformat()
    reasons = []
    taken = booked_slots(conn, room_id, d, ignore_rental_id)
    from .lessons import OCCUPYING
    occ = ",".join(f"'{s}'" for s in OCCUPYING)
    for s in rental_slots(conn, start_time, hours):
        if s in taken:
            reasons.append(f"{room['name']} {d} {s} 已租給 {taken[s]['renter_name']}")
        if conn.execute(f"SELECT 1 FROM lessons WHERE room_id = ? AND lesson_date = ? AND start_time = ? "
                        f"AND status IN ({occ})", (room_id, d, s)).fetchone():
            reasons.append(f"{room['name']} {d} {s} 有課")
    return reasons


def _phone(phone):
    phone = need(phone, "請填寫租借者電話")
    if len(re.sub(r"\D", "", phone)) < 8:
        raise ValidationError("電話號碼看起來不完整")
    return phone


def create_rental(conn, session, room_id, rental_date, start_time, hours, renter_name, renter_phone, note="",
                  now=None):
    now = begin(conn, session, "rental", now)
    name = need(renter_name, "請填寫租借者姓名")
    phone = _phone(renter_phone)
    d = clock.parse_date(rental_date)
    with transaction(conn):          # 檢查與寫入在同一個交易
        reasons = rental_conflicts(conn, room_id, d, start_time, hours)
        if reasons:
            raise ConflictError(reasons)
        cur = conn.execute(
            "INSERT INTO rentals(room_id, rental_date, start_time, hours, renter_name, renter_phone, note,"
            " created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (room_id, d.isoformat(), start_time, hours, name, phone, note or "", session.user_id, clock.ts(now)))
        audit.log(conn, session.user_id, "rental.create", "rental", cur.lastrowid,
                  after={"room": room_id, "date": d.isoformat(), "time": start_time, "hours": hours, "name": name},
                  now=now)
    return cur.lastrowid


def update_rental(conn, session, rental_id, now=None, **changes):
    """可改：rental_date, start_time, hours, room_id, renter_name, renter_phone, note。"""
    now = begin(conn, session, "rental", now)
    r = row_or_error(conn, "SELECT * FROM rentals WHERE id = ?", (rental_id,), "找不到租借紀錄")
    if r["status"] != "booked":
        raise ValidationError("已取消的租借不能修改")
    allowed = {"rental_date", "start_time", "hours", "room_id", "renter_name", "renter_phone", "note"}
    bad = set(changes) - allowed
    if bad:
        raise ValidationError(f"不能修改：{', '.join(bad)}")
    new = {k: changes.get(k, r[k]) for k in allowed}
    new["rental_date"] = clock.parse_date(new["rental_date"]).isoformat()
    new["renter_name"] = need(new["renter_name"], "請填寫租借者姓名")
    new["renter_phone"] = _phone(new["renter_phone"])
    with transaction(conn):
        reasons = rental_conflicts(conn, new["room_id"], new["rental_date"], new["start_time"], new["hours"],
                                   ignore_rental_id=rental_id)
        if reasons:
            raise ConflictError(reasons)
        conn.execute("UPDATE rentals SET rental_date=?, start_time=?, hours=?, room_id=?, renter_name=?, "
                     "renter_phone=?, note=? WHERE id = ?",
                     (new["rental_date"], new["start_time"], new["hours"], new["room_id"], new["renter_name"],
                      new["renter_phone"], new["note"] or "", rental_id))
        audit.log(conn, session.user_id, "rental.update", "rental", rental_id,
                  before={k: r[k] for k in allowed}, after=new, now=now)


def cancel_rental(conn, session, rental_id, reason, now=None):
    now = begin(conn, session, "rental", now)
    reason = need(reason, "請填寫取消原因")
    r = row_or_error(conn, "SELECT * FROM rentals WHERE id = ?", (rental_id,), "找不到租借紀錄")
    if r["status"] != "booked":
        raise ValidationError("這筆租借已經取消了")
    if r["attended"] is not None:
        raise ValidationError("已確認到場狀況的租借不能取消")
    with transaction(conn):
        conn.execute("UPDATE rentals SET status = 'cancelled', cancel_reason = ? WHERE id = ?", (reason, rental_id))
        audit.log(conn, session.user_id, "rental.cancel", "rental", rental_id, after={"reason": reason}, now=now)


def set_attended(conn, session, rental_id, attended, now=None):
    """attended：True 有來練 / False 沒來 / None 改回尚未確認。"""
    now = begin(conn, session, "rental", now)
    r = row_or_error(conn, "SELECT * FROM rentals WHERE id = ?", (rental_id,), "找不到租借紀錄")
    if r["status"] != "booked":
        raise ValidationError("已取消的租借不能勾選到場")
    if attended is not None and clock.parse_date(r["rental_date"]) > now.date():
        raise ValidationError("還沒到租借日，不能勾選是否有來練")
    val = None if attended is None else int(bool(attended))
    with transaction(conn):
        conn.execute("UPDATE rentals SET attended = ?, attended_at = ?, attended_by = ? WHERE id = ?",
                     (val, None if val is None else clock.ts(now), None if val is None else session.user_id,
                      rental_id))
        audit.log(conn, session.user_id, "rental.attended", "rental", rental_id,
                  before={"attended": r["attended"]}, after={"attended": val}, now=now)


def rentals_between(conn, start_date, end_date, room_id=None, include_cancelled=False):
    sql = ("SELECT x.*, r.name AS room, u.display_name AS created_name FROM rentals x "
           "JOIN rooms r ON r.id = x.room_id JOIN users u ON u.id = x.created_by "
           "WHERE x.rental_date BETWEEN ? AND ?")
    params = [clock.parse_date(start_date).isoformat(), clock.parse_date(end_date).isoformat()]
    if room_id is not None:
        sql += " AND x.room_id = ?"
        params.append(room_id)
    if not include_cancelled:
        sql += " AND x.status = 'booked'"
    return conn.execute(sql + " ORDER BY x.rental_date, x.start_time, r.name", params).fetchall()


def get_rental(conn, rental_id):
    return conn.execute("SELECT x.*, r.name AS room FROM rentals x JOIN rooms r ON r.id = x.room_id "
                        "WHERE x.id = ?", (rental_id,)).fetchone()
