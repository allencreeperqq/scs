"""排課、調課、取消，以及異動後的「已通知」確認清單。"""
from datetime import datetime, time, timedelta
from functools import lru_cache

from .. import audit, clock
from ..config import DEFAULT_FIRST_SLOT, DEFAULT_LAST_SLOT, LESSON_MINUTES, SLOT_MINUTE
from ..db import get_setting, transaction
from ..errors import ConflictError, ValidationError
from . import payments
from ._base import begin, need, row_or_error
from .people import course_label

OCCUPYING = ("scheduled", "completed", "absent")   # 會占用老師／學生／教室時段的狀態
STATUS_LABELS = {"scheduled": "已排定", "completed": "已完成", "absent": "缺席（扣堂）",
                 "leave": "請假", "cancelled": "已取消"}


# ---------- 時段 ----------

def slots(conn):
    """所有可排的開始時間，例如 ['09:30', '10:30', ...]。"""
    first = get_setting(conn, "first_slot", DEFAULT_FIRST_SLOT)
    last = get_setting(conn, "last_slot", DEFAULT_LAST_SLOT)
    t = datetime.strptime(first, "%H:%M")
    end = datetime.strptime(last, "%H:%M")
    out = []
    while t <= end:
        out.append(t.strftime("%H:%M"))
        t += timedelta(minutes=LESSON_MINUTES)
    return out


@lru_cache(maxsize=256)
def slot_end(start_time):
    """下課時間（v1.1.4：結果快取，日曆與月報每次都會呼叫上千次）。"""
    h, m = map(int, start_time.split(":"))
    total = (h * 60 + m + LESSON_MINUTES) % (24 * 60)      # 與原本 strptime 寫法相同：跨午夜從 00 開始
    return f"{total // 60:02d}:{total % 60:02d}"


def lesson_start(lesson):
    return datetime.combine(clock.parse_date(lesson["lesson_date"]),
                            time.fromisoformat(lesson["start_time"]))


def _check_slot(conn, start_time):
    try:
        t = datetime.strptime(start_time, "%H:%M")
    except (TypeError, ValueError):
        raise ValidationError("時間格式錯誤，應為 HH:MM")
    if t.minute != SLOT_MINUTE or start_time not in slots(conn):
        raise ValidationError(f"{start_time} 不是可排課的時段（每節從 30 分開始）：{'、'.join(slots(conn))}")


# ---------- 衝突檢查 ----------

def find_conflicts(conn, enrollment_id, lesson_date, start_time, room_id, teacher_id=None,
                   ignore_lesson_id=None):
    """回傳衝突原因清單（空清單表示可以排）。"""
    reasons = []
    en = conn.execute("SELECT e.*, s.name AS student, s.archived_at AS s_arch, s.on_leave_at AS s_leave "
                      "FROM enrollments e JOIN students s ON s.id = e.student_id WHERE e.id = ?",
                      (enrollment_id,)).fetchone()
    if en is None or not en["is_active"] or en["s_arch"]:
        return ["學生或報名資料已失效"]
    if en["s_leave"]:
        return [f"{en['student']} 目前是「休」，請先到學生頁按「復課」再排課"]
    teacher_id = teacher_id or en["teacher_id"]
    d = clock.parse_date(lesson_date).isoformat()
    ignore = ignore_lesson_id or -1
    occ = ",".join(f"'{s}'" for s in OCCUPYING)

    t = conn.execute("SELECT name, archived_at FROM teachers WHERE id = ?", (teacher_id,)).fetchone()
    if t is None or t["archived_at"]:
        reasons.append("老師資料已失效")
    elif not conn.execute("SELECT 1 FROM teacher_courses WHERE teacher_id = ? AND course_type_id = ?",
                          (teacher_id, en["course_type_id"])).fetchone():
        reasons.append(f"{t['name']} 沒有教授 {course_label(conn, en['course_type_id'])}"
                       "（請換老師，或到「老師」頁幫這位老師加上這門課）")
    else:
        busy = conn.execute(f"SELECT id FROM lessons WHERE teacher_id = ? AND lesson_date = ? AND start_time = ? "
                            f"AND status IN ({occ}) AND id != ?", (teacher_id, d, start_time, ignore)).fetchone()
        if busy:
            reasons.append(f"{t['name']} 在 {d} {start_time} 已有其他課：{_what(conn, busy['id'])}")

    busy = conn.execute(f"SELECT l.id FROM lessons l JOIN enrollments e ON e.id = l.enrollment_id "
                        f"WHERE e.student_id = ? AND l.lesson_date = ? AND l.start_time = ? AND l.status IN ({occ}) "
                        f"AND l.id != ?", (en["student_id"], d, start_time, ignore)).fetchone()
    if busy:
        reasons.append(f"{en['student']} 在 {d} {start_time} 已有其他課：{_what(conn, busy['id'])}")

    if room_id is not None:            # None：只檢查老師和學生（排課視窗還沒選教室時）
        reasons += _room_reasons(conn, room_id, d, start_time, ignore)
    return reasons


def _what(conn, lesson_id):
    """「王小明（電吉他1級 EG1，陳老師，A 教室）」：說明是被哪一堂課占用。"""
    r = conn.execute("SELECT s.name AS student, t.name AS teacher, r.name AS room, e.course_type_id FROM lessons l "
                     "JOIN enrollments e ON e.id = l.enrollment_id JOIN students s ON s.id = e.student_id "
                     "JOIN teachers t ON t.id = l.teacher_id JOIN rooms r ON r.id = l.room_id WHERE l.id = ?",
                     (lesson_id,)).fetchone()
    return f"{r['student']}（{course_label(conn, r['course_type_id'])}，{r['teacher']}，{r['room']}）"


def _room_reasons(conn, room_id, d, start_time, ignore=-1):
    """教室不能用的原因。設備標籤只是說明，不限制排課（v1.1.10）。"""
    room = conn.execute("SELECT * FROM rooms WHERE id = ?", (room_id,)).fetchone()
    if room is None or not room["is_active"]:
        return ["教室不存在或已停用"]
    out = []
    occ = ",".join(f"'{s}'" for s in OCCUPYING)
    busy = conn.execute(f"SELECT id FROM lessons WHERE room_id = ? AND lesson_date = ? AND start_time = ? "
                        f"AND status IN ({occ}) AND id != ?", (room_id, d, start_time, ignore)).fetchone()
    if busy:
        out.append(f"教室 {room['name']} 在 {d} {start_time} 已被使用：{_what(conn, busy['id'])}")
    if room["kind"] == "band":
        from .rentals import booked_slots
        rent = booked_slots(conn, room_id, d).get(start_time)
        if rent:
            out.append(f"練團室 {room['name']} 在 {d} {start_time} 已租給 {rent['renter_name']}")
    return out


def unavailable_room_reasons(conn, lesson_date, start_time, ignore_lesson_id=None):
    """每間「不能用」的教室及原因，給排課畫面解釋為什麼沒有教室可選。"""
    d = clock.parse_date(lesson_date).isoformat()
    out = []
    for r in conn.execute("SELECT * FROM rooms WHERE is_active = 1 ORDER BY kind = 'band', name"):
        reasons = _room_reasons(conn, r["id"], d, start_time, ignore_lesson_id or -1)
        if reasons:
            out += reasons
    return out


def room_count(conn):
    return conn.execute("SELECT COUNT(*) FROM rooms WHERE is_active = 1").fetchone()[0]


def available_rooms(conn, enrollment_id, lesson_date, start_time, ignore_lesson_id=None):
    """該時段空著的教室。設備不限制排課（v1.1.10），只把有相關設備的排在前面當作預設。"""
    tag = conn.execute("SELECT i.required_tag FROM enrollments e JOIN course_types c ON c.id = e.course_type_id "
                       "JOIN instruments i ON i.id = c.instrument_id WHERE e.id = ?", (enrollment_id,)).fetchone()[0]
    d = clock.parse_date(lesson_date).isoformat()
    free = [r for r in conn.execute("SELECT * FROM rooms WHERE is_active = 1 ORDER BY kind = 'band', name").fetchall()
            if not _room_reasons(conn, r["id"], d, start_time, ignore_lesson_id or -1)]
    return sorted(free, key=lambda r: bool(tag) and tag not in r["equipment_tags"].split(","))


# ---------- 排課 ----------

def schedule_lesson(conn, session, enrollment_id, lesson_date, start_time, room_id, teacher_id=None,
                    makeup_of=None, now=None, reason=None, batch=()):
    """batch：整批排課時，同一批已經排進去的課堂 id（只用來說明原因）。
    reason：安排調課（makeup_of）時必填的調課原因，寫進紀錄與月報摘要。"""
    now = begin(conn, session, "schedule", now)
    if makeup_of:
        reason = need(reason, "請填寫調課原因")
    _check_slot(conn, start_time)
    d = clock.parse_date(lesson_date)
    en = row_or_error(conn, "SELECT * FROM enrollments WHERE id = ?", (enrollment_id,), "找不到報名資料")
    teacher_id = teacher_id or en["teacher_id"]

    with transaction(conn):            # 檢查與寫入在同一個交易，避免同時排進同一個時段
        return _schedule_locked(conn, session, en, enrollment_id, d, start_time, room_id, teacher_id, makeup_of, now,
                                reason, batch)


def _schedule_locked(conn, session, en, enrollment_id, d, start_time, room_id, teacher_id, makeup_of, now,
                     reason=None, batch=()):
    reasons = find_conflicts(conn, enrollment_id, d, start_time, room_id, teacher_id)
    if makeup_of:
        orig = row_or_error(conn, "SELECT * FROM lessons WHERE id = ?", (makeup_of,), "找不到原課堂")
        if orig["status"] != "leave" or orig["enrollment_id"] != enrollment_id:
            raise ValidationError("只有已請假的課堂可以安排調課")
        if conn.execute("SELECT 1 FROM lessons WHERE makeup_of = ? AND status != 'cancelled'",
                        (makeup_of,)).fetchone():
            raise ValidationError("這堂課已經安排過調課")
        payment_id = orig["payment_id"]
        b = payments.balance(conn, payment_id, d)
        if d > b.valid_until or b.unscheduled <= 0:
            reasons += payments.why_no_credit(conn, enrollment_id, d, payment_id)[0]
    else:
        payment_id = payments.pick_payment_for(conn, enrollment_id, d)
        if payment_id is None:
            reasons += payments.why_no_credit(conn, enrollment_id, d, batch=batch)[0]
    if reasons:
        raise ConflictError(reasons)

    cur = conn.execute(
        "INSERT INTO lessons(enrollment_id, payment_id, teacher_id, room_id, lesson_date, start_time,"
        " makeup_of, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (enrollment_id, payment_id, teacher_id, room_id, d.isoformat(), start_time, makeup_of,
         session.user_id, clock.ts(now)))
    summary = None
    if makeup_of:
        summary = (f"安排調課：{_who(conn, cur.lastrowid)} {orig['lesson_date']} {orig['start_time']} 請假 → "
                   f"{d.isoformat()} {start_time}" + f"（原因：{reason}）")
        conn.execute("UPDATE lessons SET status_note = ? WHERE id = ?", (f"調課：{reason}", cur.lastrowid))
    audit.log(conn, session.user_id, "lesson.create", "lesson", cur.lastrowid,
              after={"date": d.isoformat(), "time": start_time, "room": room_id, "teacher": teacher_id,
                     "makeup_of": makeup_of, "reason": reason}, summary=summary, now=now)
    if makeup_of:
        _notify_both(conn, cur.lastrowid, "調課", now)
    return cur.lastrowid


def schedule_weekly(conn, session, enrollment_id, first_date, start_time, room_id, count, now=None):
    """固定每週同時段批次排課；任何一堂排不進去（時段衝突、堂數不夠、超過到期日）整批都不寫入，並列出所有原因。"""
    d0 = clock.parse_date(first_date)
    problems, ids = [], []
    with transaction(conn):
        for i in range(count):
            d = d0 + timedelta(weeks=i)
            try:
                ids.append(schedule_lesson(conn, session, enrollment_id, d, start_time, room_id, now=now,
                                           batch=tuple(ids)))
            except ConflictError as e:
                problems += [f"{d.isoformat()}：{x}" for x in e.reasons]
        if problems:
            raise ConflictError(problems)      # 整批回滾
    return ids


def _who(conn, lesson_id):
    r = conn.execute("SELECT s.name FROM lessons l JOIN enrollments e ON e.id = l.enrollment_id "
                     "JOIN students s ON s.id = e.student_id WHERE l.id = ?", (lesson_id,)).fetchone()
    return r[0] if r else ""


def _place(conn, date_s, time_s, room_id, teacher_id):
    room = conn.execute("SELECT name FROM rooms WHERE id = ?", (room_id,)).fetchone()
    teacher = conn.execute("SELECT name FROM teachers WHERE id = ?", (teacher_id,)).fetchone()
    return f"{date_s} {time_s} {room[0] if room else ''} {teacher[0] if teacher else ''}"


def past_expiry(d, until):
    d = clock.parse_date(d)
    return (f"超過到期日：這堂課的繳費到期日是 {until.isoformat()}，{d.isoformat()} 晚了 {(d - until).days} 天"
            "（需要的話可以申請延長時間，核准後再排）")


def reschedule_lesson(conn, session, lesson_id, lesson_date=None, start_time=None, room_id=None,
                      teacher_id=None, now=None, reason=None):
    """調整課堂（日期、時段、教室、老師）。必須填寫調課原因，寫進課堂備註、稽核紀錄與月報摘要。"""
    now = begin(conn, session, "schedule", now)
    reason = need(reason, "請填寫調課原因")
    les = row_or_error(conn, "SELECT * FROM lessons WHERE id = ?", (lesson_id,), "找不到課堂")
    if les["status"] != "scheduled":
        raise ValidationError(f"課堂狀態為「{STATUS_LABELS[les['status']]}」，不能調整")
    if conn.execute("SELECT 1 FROM attendance WHERE lesson_id = ? AND revoked_at IS NULL", (lesson_id,)).fetchone():
        raise ValidationError("已有人簽到的課堂不能調整")
    new = {"lesson_date": clock.parse_date(lesson_date or les["lesson_date"]).isoformat(),
           "start_time": start_time or les["start_time"], "room_id": room_id or les["room_id"],
           "teacher_id": teacher_id or les["teacher_id"]}
    _check_slot(conn, new["start_time"])
    with transaction(conn):
        reasons = find_conflicts(conn, les["enrollment_id"], new["lesson_date"], new["start_time"], new["room_id"],
                                 new["teacher_id"], ignore_lesson_id=lesson_id)
        until = payments.valid_until(conn, les["payment_id"])
        if clock.parse_date(new["lesson_date"]) > until:
            reasons.append(past_expiry(new["lesson_date"], until))
        if reasons:
            raise ConflictError(reasons)
        if all(new[k] == les[k] for k in new):
            raise ValidationError("日期、時段、教室、老師都沒有改變")
        conn.execute("UPDATE lessons SET lesson_date = ?, start_time = ?, room_id = ?, teacher_id = ?, "
                     "status_note = ? WHERE id = ?",
                     (new["lesson_date"], new["start_time"], new["room_id"], new["teacher_id"],
                      f"調課（原 {les['lesson_date'][5:]} {les['start_time']}）：{reason}", lesson_id))
        audit.log(conn, session.user_id, "lesson.reschedule", "lesson", lesson_id,
                  before={k: les[k] for k in new}, after=dict(new, reason=reason),
                  summary=f"調課：{_who(conn, lesson_id)} "
                          f"{_place(conn, les['lesson_date'], les['start_time'], les['room_id'], les['teacher_id'])}"
                          f" → {_place(conn, new['lesson_date'], new['start_time'], new['room_id'], new['teacher_id'])}"
                          f"（原因：{reason}）", now=now)
        _notify_both(conn, lesson_id, "課堂異動", now)


def preview_move(conn, lesson_id, lesson_date, start_time, room_id, teacher_id, keep_room=False):
    """拖曳調課時的即時預覽（只讀，不寫入）：放在這裡會變成怎樣、能不能放。

    keep_room=False：原教室在新時段不能用時，自動換成第一間可用的教室（和放開後的實際調課一致）。
    回傳 {"target": {lesson_date, start_time, room_id, teacher_id}, "reasons": [不能放的原因], "note": 補充說明}。
    """
    les = conn.execute("SELECT * FROM lessons WHERE id = ?", (lesson_id,)).fetchone()
    if les is None:
        return {"target": None, "reasons": ["找不到課堂"], "note": ""}
    d = clock.parse_date(lesson_date).isoformat()
    target = {"lesson_date": d, "start_time": start_time, "room_id": room_id, "teacher_id": teacher_id}
    note = ""
    if not keep_room:
        free = available_rooms(conn, les["enrollment_id"], d, start_time, ignore_lesson_id=lesson_id)
        ids = [r["id"] for r in free]
        if ids and room_id not in ids:
            target["room_id"] = ids[0]
            note = f"原教室那時不能用，自動改到 {free[0]['name']}"
    reasons = []
    if les["status"] != "scheduled":
        reasons.append(f"課堂狀態為「{STATUS_LABELS[les['status']]}」，不能調整")
    reasons += find_conflicts(conn, les["enrollment_id"], d, start_time, target["room_id"], teacher_id,
                              ignore_lesson_id=lesson_id)
    until = payments.valid_until(conn, les["payment_id"])
    if clock.parse_date(d) > until:
        reasons.append(past_expiry(d, until))
    return {"target": target, "reasons": reasons, "note": note}


def cancel_lesson(conn, session, lesson_id, reason, now=None):
    now = begin(conn, session, "schedule", now)
    reason = need(reason, "請填寫取消原因")
    les = row_or_error(conn, "SELECT * FROM lessons WHERE id = ?", (lesson_id,), "找不到課堂")
    if les["status"] != "scheduled":
        raise ValidationError(f"課堂狀態為「{STATUS_LABELS[les['status']]}」，不能取消")
    if conn.execute("SELECT 1 FROM attendance WHERE lesson_id = ? AND revoked_at IS NULL", (lesson_id,)).fetchone():
        raise ValidationError("已有人簽到的課堂不能取消")
    with transaction(conn):
        conn.execute("UPDATE lessons SET status = 'cancelled', status_note = ? WHERE id = ?", (reason, lesson_id))
        audit.log(conn, session.user_id, "lesson.cancel", "lesson", lesson_id, after={"reason": reason},
                  summary=f"取消課堂：{_who(conn, lesson_id)} {les['lesson_date']} {les['start_time']}（原因：{reason}）",
                  now=now)
        _notify_both(conn, lesson_id, "課堂取消", now)


# ---------- 查詢（日曆用） ----------

def lessons_between(conn, start_date, end_date, teacher_id=None, room_id=None, student_id=None,
                    instrument_id=None, course_type_id=None, include_cancelled=False):
    sql = ("SELECT l.*, s.name AS student, s.id AS student_id, t.name AS teacher, r.name AS room, "
           "e.course_type_id, c.instrument_id, i.name AS instrument, c.level, "
           "(SELECT p.kind FROM payments p WHERE p.id = l.payment_id) AS pay_kind, "
           "(SELECT COUNT(*) FROM attendance a WHERE a.lesson_id = l.id AND a.party = 'student' "
           " AND a.revoked_at IS NULL) AS student_in, "
           "(SELECT COUNT(*) FROM attendance a WHERE a.lesson_id = l.id AND a.party = 'teacher' "
           " AND a.revoked_at IS NULL) AS teacher_in "
           "FROM lessons l JOIN enrollments e ON e.id = l.enrollment_id JOIN students s ON s.id = e.student_id "
           "JOIN teachers t ON t.id = l.teacher_id JOIN rooms r ON r.id = l.room_id "
           "JOIN course_types c ON c.id = e.course_type_id JOIN instruments i ON i.id = c.instrument_id "
           "WHERE l.lesson_date BETWEEN ? AND ?")
    params = [clock.parse_date(start_date).isoformat(), clock.parse_date(end_date).isoformat()]
    for col, val in (("l.teacher_id", teacher_id), ("l.room_id", room_id), ("s.id", student_id),
                     ("c.instrument_id", instrument_id), ("e.course_type_id", course_type_id)):
        if val is not None:
            sql += f" AND {col} = ?"
            params.append(val)
    if not include_cancelled:
        sql += " AND l.status != 'cancelled'"
    return conn.execute(sql + " ORDER BY l.lesson_date, l.start_time, r.name", params).fetchall()


# ---------- 通知確認清單 ----------

def _notify_both(conn, lesson_id, kind, now):
    les = conn.execute("SELECT l.*, s.name AS student, t.name AS teacher, r.name AS room FROM lessons l "
                       "JOIN enrollments e ON e.id = l.enrollment_id JOIN students s ON s.id = e.student_id "
                       "JOIN teachers t ON t.id = l.teacher_id JOIN rooms r ON r.id = l.room_id WHERE l.id = ?",
                       (lesson_id,)).fetchone()
    when = f"{les['lesson_date']} {les['start_time']}–{slot_end(les['start_time'])}"
    if les["status"] == "cancelled":
        detail = f"原定 {when} 的課程已取消"
    elif les["status"] == "leave":
        detail = f"{when} 的課程已登記請假，請記得在期限內安排調課"
    else:
        detail = f"課程時間為 {when}，教室 {les['room']}"
    for target, name in (("student", les["student"]), ("teacher", les["teacher"])):
        msg = f"【{kind}通知】{name} 您好，{les['student']}（授課：{les['teacher']}）{detail}。"
        conn.execute("INSERT INTO notifications(lesson_id, target, message, created_at) VALUES (?,?,?,?)",
                     (lesson_id, target, msg, clock.ts(now)))


def pending_notifications(conn):
    return conn.execute(
        "SELECT n.*, s.name AS student, s.phone AS student_phone, t.name AS teacher, t.phone AS teacher_phone "
        "FROM notifications n JOIN lessons l ON l.id = n.lesson_id JOIN enrollments e ON e.id = l.enrollment_id "
        "JOIN students s ON s.id = e.student_id JOIN teachers t ON t.id = l.teacher_id "
        "WHERE n.notified_at IS NULL ORDER BY n.id").fetchall()


def mark_notified(conn, session, notification_id, now=None):
    now = begin(conn, session, "notify", now)
    with transaction(conn):
        n = conn.execute("UPDATE notifications SET notified_at = ?, notified_by = ? "
                         "WHERE id = ? AND notified_at IS NULL", (clock.ts(now), session.user_id, notification_id))
        if n.rowcount == 0:
            raise ValidationError("此通知不存在或已確認")
        audit.log(conn, session.user_id, "notification.done", "notification", notification_id, now=now)
