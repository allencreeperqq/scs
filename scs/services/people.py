"""學生、老師、教室、報名（建檔）。"""
import re
from datetime import date

from .. import audit, clock
from ..db import transaction
from ..errors import ValidationError
from ._base import begin, need, row_or_error

STUDENT_FIELDS = ("name", "birthday", "phone", "contact", "guardian", "note", "gender", "student_type", "club_name")
GENDERS = {"M": "男", "F": "女", "O": "其他"}
STUDENT_TYPES = {"general": "一般學生", "club": "社團學生", "adult": "社會人士"}
TEACHER_FIELDS = ("name", "phone", "contact", "hourly_rate", "note", "color")
# 老師在日曆上的顏色（沒指定時依老師編號使用），彼此差異明顯；超過這些數量時自動產生其他顏色
TEACHER_PALETTE = ["#e6194b", "#3cb44b", "#4363d8", "#f58231", "#911eb4", "#42d4f4", "#f032e6", "#9a6324",
                   "#469990", "#800000", "#808000", "#000075", "#bfa300", "#dcbeff", "#aaffc3", "#ff7f50"]


def teacher_color(teacher_id, color=None):
    if color:
        return color
    n = teacher_id - 1
    if n < len(TEACHER_PALETTE):
        return TEACHER_PALETTE[n]
    hue, light = (n * 0.61803) % 1 * 12, (0.35, 0.5, 0.65)[n % 3]      # 黃金比例取色相：相鄰編號的顏色差很多
    a = 0.6 * min(light, 1 - light)
    rgb = []
    for k in (0, 8, 4):                              # HSL → RGB
        t = (k + hue) % 12
        rgb.append(round(255 * (light - a * max(-1, min(t - 3, 9 - t, 1)))))
    return "#{:02x}{:02x}{:02x}".format(*rgb)


def teacher_colors(conn):
    """{老師 id: 顏色}"""
    return {r["id"]: teacher_color(r["id"], r["color"]) for r in conn.execute("SELECT id, color FROM teachers")}


def age(birthday, today=None):
    if not birthday:
        return None
    b, t = date.fromisoformat(birthday), today or date.today()
    return t.year - b.year - ((t.month, t.day) < (b.month, b.day))


def course_code(instrument, level):
    """課程英文簡寫：EG2、KB3；不分級的課程直接是簡寫（DAW、HCG）。沒有設定簡寫回傳空字串。"""
    from ..config import COURSE_CODES, SINGLE_LEVEL_COURSES
    code = COURSE_CODES.get(instrument, "")
    if not code or instrument in SINGLE_LEVEL_COURSES:
        return code
    return f"{code}{level}"


def course_name(instrument, level, with_code=True):
    """「電吉他2級 EG2」「DAW」「Hand Craft Guitar HCG」。with_code=False 只要中文名稱。"""
    from ..config import SINGLE_LEVEL_COURSES
    base = instrument if instrument in SINGLE_LEVEL_COURSES else f"{instrument}{level}級"
    code = course_code(instrument, level) if with_code else ""
    return f"{base} {code}" if code and code != base else base


def course_label(conn, course_type_id):
    r = conn.execute("SELECT i.name, c.level FROM course_types c JOIN instruments i ON i.id = c.instrument_id "
                     "WHERE c.id = ?", (course_type_id,)).fetchone()
    return course_name(r["name"], r["level"]) if r else "?"


def list_course_types(conn):
    return conn.execute(
        "SELECT c.id, i.name AS instrument, c.level FROM course_types c "
        "JOIN instruments i ON i.id = c.instrument_id WHERE c.is_active = 1 ORDER BY i.id, c.level").fetchall()


# ---------- 學生 ----------

def parse_birthday(text, today=None):
    """把輸入的生日轉成 YYYY-MM-DD：接受 2012-05-01、2012/5/1、2012.5.1、20120501；不是合理的日期回傳 None。"""
    m = re.fullmatch(r"\s*(\d{4})(?:[-/.](\d{1,2})[-/.](\d{1,2})|(\d{2})(\d{2}))\s*", text or "", re.ASCII)
    if not m:
        return None
    try:
        d = date(int(m[1]), int(m[2] or m[4]), int(m[3] or m[5]))
    except ValueError:
        return None
    return d.isoformat() if date(1900, 1, 1) <= d <= (today or date.today()) else None


def _birthday(birthday, today):
    """生日必填（v1.1.6），格式 YYYY-MM-DD，不可以是未來的日期。"""
    if not birthday:
        raise ValidationError("請填寫學生生日（必填）")
    try:
        d = date.fromisoformat(str(birthday))
    except ValueError:
        raise ValidationError("生日格式錯誤，應為 YYYY-MM-DD")
    if d > today:
        raise ValidationError("生日不可以是未來的日期")
    return d.isoformat()


def _student_kind(gender, student_type, club_name):
    """性別（可不填）；身分：一般學生／社團學生（要填社團名稱）／社會人士。"""
    if gender in ("", None):
        gender = None
    elif gender not in GENDERS:
        raise ValidationError("性別只能是男、女或其他")
    student_type = student_type or "general"
    if student_type not in STUDENT_TYPES:
        raise ValidationError("學生身分只能是一般學生、社團學生或社會人士")
    club_name = (club_name or "").strip()
    if student_type == "club":
        club_name = need(club_name, "社團學生請填寫社團名稱")
    else:
        club_name = ""
    return gender, student_type, club_name


def student_kind_text(row):
    """「社團學生（吉他社）」「社會人士」「一般學生」。"""
    keys = row.keys() if hasattr(row, "keys") else row
    t = row["student_type"] if "student_type" in keys else "general"
    label = STUDENT_TYPES.get(t or "general", "一般學生")
    return f"{label}（{row['club_name']}）" if t == "club" and row["club_name"] else label


def create_student(conn, session, name, birthday=None, phone="", contact="", guardian="", note="", now=None,
                   gender=None, student_type="general", club_name=""):
    now = begin(conn, session, "student_create", now)
    name = need(name, "學生姓名不可空白")
    birthday = _birthday(birthday, now.date())
    gender, student_type, club_name = _student_kind(gender, student_type, club_name)
    with transaction(conn):
        cur = conn.execute(
            "INSERT INTO students(name, birthday, phone, contact, guardian, note, created_at, created_by,"
            " gender, student_type, club_name) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (name, birthday, phone, contact, guardian, note, clock.ts(now), session.user_id, gender, student_type,
             club_name))
        audit.log(conn, session.user_id, "student.create", "student", cur.lastrowid,
                  after={"name": name, "phone": phone}, summary=f"新增學生：{name}", now=now)
    return cur.lastrowid


def update_student(conn, session, student_id, now=None, **changes):
    now = begin(conn, session, "student_update", now)
    bad = set(changes) - set(STUDENT_FIELDS)
    if bad:
        raise ValidationError(f"不可修改的欄位：{', '.join(bad)}")
    if "name" in changes:
        changes["name"] = need(changes["name"], "學生姓名不可空白")
    before = row_or_error(conn, "SELECT * FROM students WHERE id = ? AND archived_at IS NULL",
                          (student_id,), "找不到學生")
    if "birthday" in changes:
        changes["birthday"] = _birthday(changes["birthday"], now.date())
    if {"gender", "student_type", "club_name"} & set(changes):
        merged = {k: changes.get(k, before[k]) for k in ("gender", "student_type", "club_name")}
        g, t, c = _student_kind(merged["gender"], merged["student_type"], merged["club_name"])
        for k, v in (("gender", g), ("student_type", t), ("club_name", c)):
            if k in changes or before[k] != v:
                changes[k] = v
    changes = {k: v for k, v in changes.items() if before[k] != v}
    if not changes:
        return
    with transaction(conn):
        for k, v in changes.items():
            conn.execute(f"UPDATE students SET {k} = ? WHERE id = ?", (v, student_id))
        audit.log(conn, session.user_id, "student.update", "student", student_id,
                  before={k: before[k] for k in changes}, after=changes, now=now)


def archive_student(conn, session, student_id, reason, now=None):
    """刪除（封存）學生。一般職員也可以，但會列入月度摘要。"""
    now = begin(conn, session, "student_archive", now)
    reason = need(reason, "請填寫刪除原因")
    st = row_or_error(conn, "SELECT * FROM students WHERE id = ? AND archived_at IS NULL",
                      (student_id,), "找不到學生")
    future = conn.execute(
        "SELECT COUNT(*) FROM lessons l JOIN enrollments e ON e.id = l.enrollment_id "
        "WHERE e.student_id = ? AND l.status = 'scheduled' AND l.lesson_date >= ?",
        (student_id, now.date().isoformat())).fetchone()[0]
    if future:
        raise ValidationError(f"此學生還有 {future} 堂未上的課，請先取消課堂再刪除")
    with transaction(conn):
        conn.execute("UPDATE students SET archived_at = ?, archived_by = ?, archive_reason = ? WHERE id = ?",
                     (clock.ts(now), session.user_id, reason, student_id))
        conn.execute("UPDATE enrollments SET is_active = 0 WHERE student_id = ?", (student_id,))
        audit.log(conn, session.user_id, "student.archive", "student", student_id,
                  before=dict(st), summary=f"刪除學生：{st['name']}（原因：{reason}）", now=now)


def search_students(conn, keyword="", include_archived=False, limit=200, on_leave=None, teacher_id=None):
    """on_leave：None 全部、True 只列「休」、False 不含「休」。teacher_id：只列目前報名這位老師的學生（v1.1.8）。"""
    sql = "SELECT * FROM students WHERE 1=1"
    params = []
    if not include_archived:
        sql += " AND archived_at IS NULL"
    if on_leave is True:
        sql += " AND on_leave_at IS NOT NULL"
    elif on_leave is False:
        sql += " AND on_leave_at IS NULL"
    if teacher_id is not None:
        sql += " AND id IN (SELECT student_id FROM enrollments WHERE teacher_id = ? AND is_active = 1)"
        params.append(teacher_id)
    if keyword:
        sql += " AND (name LIKE ? OR phone LIKE ? OR club_name LIKE ?)"       # v1.1.6：也可以用社團名稱找
        params += [f"%{keyword}%", f"%{keyword}", f"%{keyword}%"]
    sql += " ORDER BY name LIMIT ?"
    return conn.execute(sql, params + [limit]).fetchall()


def set_on_leave(conn, session, student_id, reason, cancel_future=False, now=None):
    """標記「休」：長期不來上課但保留資料。之後不能排課，報表的學生堂數不再列出。

    還有未上的課時：cancel_future=True 會一併取消（原因「休」），否則拒絕。
    """
    now = begin(conn, session, "student_update", now)
    reason = need(reason, "請填寫休的原因（例如：出國半年、準備考試）")
    st = row_or_error(conn, "SELECT * FROM students WHERE id = ? AND archived_at IS NULL", (student_id,), "找不到學生")
    if st["on_leave_at"]:
        raise ValidationError(f"{st['name']} 已經是「休」")
    future = conn.execute(
        "SELECT l.id FROM lessons l JOIN enrollments e ON e.id = l.enrollment_id "
        "WHERE e.student_id = ? AND l.status = 'scheduled' AND l.lesson_date >= ?",
        (student_id, now.date().isoformat())).fetchall()
    if future and not cancel_future:
        raise ValidationError(f"{st['name']} 還有 {len(future)} 堂未上的課，請選擇一併取消")
    with transaction(conn):
        for f in future:
            conn.execute("UPDATE lessons SET status = 'cancelled', status_note = ? WHERE id = ?",
                         (f"學生休：{reason}", f["id"]))
        conn.execute("UPDATE students SET on_leave_at = ?, on_leave_by = ?, on_leave_reason = ? WHERE id = ?",
                     (clock.ts(now), session.user_id, reason, student_id))
        audit.log(conn, session.user_id, "student.on_leave", "student", student_id,
                  after={"reason": reason, "cancelled_lessons": [f["id"] for f in future]},
                  summary=f"學生「休」：{st['name']}（{reason}）" + (f"，取消 {len(future)} 堂未上的課" if future else ""),
                  now=now)
    return len(future)


def resume_student(conn, session, student_id, now=None):
    """取消「休」，恢復上課。"""
    now = begin(conn, session, "student_update", now)
    st = row_or_error(conn, "SELECT * FROM students WHERE id = ? AND archived_at IS NULL", (student_id,), "找不到學生")
    if not st["on_leave_at"]:
        raise ValidationError(f"{st['name']} 不是「休」")
    with transaction(conn):
        conn.execute("UPDATE students SET on_leave_at = NULL, on_leave_by = NULL, on_leave_reason = NULL "
                     "WHERE id = ?", (student_id,))
        audit.log(conn, session.user_id, "student.resume", "student", student_id,
                  before={"on_leave_at": st["on_leave_at"], "reason": st["on_leave_reason"]},
                  summary=f"學生復課：{st['name']}", now=now)


# ---------- 老師 ----------

def create_teacher(conn, session, name, course_type_ids, phone="", contact="", hourly_rate=None, note="",
                   now=None):
    now = begin(conn, session, "teacher_create", now)
    name = need(name, "老師姓名不可空白")
    if not course_type_ids:
        raise ValidationError("請至少選擇一種可教課程")
    with transaction(conn):
        cur = conn.execute(
            "INSERT INTO teachers(name, phone, contact, hourly_rate, note, created_at) VALUES (?,?,?,?,?,?)",
            (name, phone, contact, hourly_rate, note, clock.ts(now)))
        tid = cur.lastrowid
        conn.executemany("INSERT INTO teacher_courses(teacher_id, course_type_id) VALUES (?, ?)",
                         [(tid, c) for c in course_type_ids])
        audit.log(conn, session.user_id, "teacher.create", "teacher", tid,
                  after={"name": name, "courses": list(course_type_ids)}, summary=f"新增老師：{name}", now=now)
    return tid


def set_teacher_courses(conn, session, teacher_id, course_type_ids, now=None):
    now = begin(conn, session, "teacher_update", now)
    if not course_type_ids:
        raise ValidationError("請至少選擇一種可教課程")
    with transaction(conn):
        before = [r[0] for r in conn.execute(
            "SELECT course_type_id FROM teacher_courses WHERE teacher_id = ?", (teacher_id,))]
        conn.execute("DELETE FROM teacher_courses WHERE teacher_id = ?", (teacher_id,))
        conn.executemany("INSERT INTO teacher_courses(teacher_id, course_type_id) VALUES (?, ?)",
                         [(teacher_id, c) for c in course_type_ids])
        audit.log(conn, session.user_id, "teacher.courses", "teacher", teacher_id,
                  before={"courses": before}, after={"courses": list(course_type_ids)}, now=now)


def archive_teacher(conn, session, teacher_id, reason, password, now=None):
    from ..auth import reauthenticate
    now = begin(conn, session, "teacher_archive", now)
    reauthenticate(conn, session, password)
    reason = need(reason, "請填寫刪除原因")
    t = row_or_error(conn, "SELECT * FROM teachers WHERE id = ? AND archived_at IS NULL",
                     (teacher_id,), "找不到老師")
    future = conn.execute("SELECT COUNT(*) FROM lessons WHERE teacher_id = ? AND status = 'scheduled' "
                          "AND lesson_date >= ?", (teacher_id, now.date().isoformat())).fetchone()[0]
    if future:
        raise ValidationError(f"此老師還有 {future} 堂未上的課，請先調整課堂")
    with transaction(conn):
        conn.execute("UPDATE teachers SET archived_at = ?, archived_by = ?, archive_reason = ? WHERE id = ?",
                     (clock.ts(now), session.user_id, reason, teacher_id))
        audit.log(conn, session.user_id, "teacher.archive", "teacher", teacher_id, before=dict(t),
                  summary=f"刪除老師：{t['name']}（原因：{reason}）", now=now)


def teacher_student_counts(conn):
    """{老師 id: 目前報名的學生人數}（不含已刪除的學生與報名）。"""
    return dict(conn.execute("SELECT e.teacher_id, COUNT(DISTINCT e.student_id) FROM enrollments e "
                             "JOIN students s ON s.id = e.student_id WHERE e.is_active = 1 AND s.archived_at IS NULL "
                             "GROUP BY e.teacher_id").fetchall())


def list_teachers(conn, include_archived=False):
    sql = "SELECT * FROM teachers" + ("" if include_archived else " WHERE archived_at IS NULL")
    return conn.execute(sql + " ORDER BY name").fetchall()


# ---------- 教室 ----------

ROOM_KINDS = {"lesson": "一般教室", "band": "練團室"}


# 教室設備（畫面上用勾選的；資料庫存代碼）
EQUIPMENT = {"piano": "鋼琴", "drum": "鼓組", "amp": "音箱"}


def equipment_text(equipment_tags):
    """「piano,drum」→「鋼琴、鼓組」；以前手動輸入的其他標籤照原文顯示。"""
    return "、".join(EQUIPMENT.get(t, t) for t in normalize_tags(equipment_tags).split(",") if t)


def normalize_tags(equipment_tags):
    """設備標籤：逗號（全形、半形都可以）分隔，去空白、轉小寫、去重複。"""
    out = []
    for t in re.split(r"[,，、\s]+", equipment_tags or ""):
        t = t.strip().lower()
        if t and t not in out:
            out.append(t)
    return ",".join(out)


def create_room(conn, session, name, equipment_tags="", now=None, kind="lesson"):
    now = begin(conn, session, "room_manage", now)
    name = need(name, "教室名稱不可空白")
    equipment_tags = normalize_tags(equipment_tags)
    if kind not in ROOM_KINDS:
        raise ValidationError("教室類型只能是一般教室或練團室")
    old = conn.execute("SELECT * FROM rooms WHERE name = ?", (name,)).fetchone()
    if old is not None and old["is_active"]:
        raise ValidationError("已經有同名的教室")
    if old is not None:                     # 之前刪除過的同名教室：重新啟用（過去的課堂紀錄仍連到它）
        with transaction(conn):
            conn.execute("UPDATE rooms SET is_active = 1, equipment_tags = ?, kind = ? WHERE id = ?",
                         (equipment_tags, kind, old["id"]))
            audit.log(conn, session.user_id, "room.restore", "room", old["id"],
                      after={"name": name, "equipment_tags": equipment_tags, "kind": kind},
                      summary=f"重新啟用{ROOM_KINDS[kind]}：{name}", now=now)
        return old["id"]
    with transaction(conn):
        cur = conn.execute("INSERT INTO rooms(name, equipment_tags, kind) VALUES (?, ?, ?)",
                           (name, equipment_tags, kind))
        audit.log(conn, session.user_id, "room.create", "room", cur.lastrowid,
                  after={"name": name, "equipment_tags": equipment_tags, "kind": kind},
                  summary=f"新增{ROOM_KINDS[kind]}：{name}", now=now)
    return cur.lastrowid


def set_room_kind(conn, session, room_id, kind, now=None):
    now = begin(conn, session, "room_manage", now)
    if kind not in ROOM_KINDS:
        raise ValidationError("教室類型只能是一般教室或練團室")
    room = row_or_error(conn, "SELECT * FROM rooms WHERE id = ?", (room_id,), "找不到教室")
    if kind == "lesson" and conn.execute("SELECT 1 FROM rentals WHERE room_id = ? AND status = 'booked' "
                                         "AND rental_date >= ?", (room_id, now.date().isoformat())).fetchone():
        raise ValidationError(f"{room['name']} 還有未來的租借，不能改回一般教室")
    with transaction(conn):
        conn.execute("UPDATE rooms SET kind = ? WHERE id = ?", (kind, room_id))
        audit.log(conn, session.user_id, "room.kind", "room", room_id, before={"kind": room["kind"]},
                  after={"kind": kind}, summary=f"{room['name']} 改為{ROOM_KINDS[kind]}", now=now)


def _future_use(conn, room_id, today):
    """這間教室之後還有幾堂已排的課、幾筆租借。"""
    lessons_n = conn.execute("SELECT COUNT(*) FROM lessons WHERE room_id = ? AND status = 'scheduled' "
                             "AND lesson_date >= ?", (room_id, today)).fetchone()[0]
    rentals_n = conn.execute("SELECT COUNT(*) FROM rentals WHERE room_id = ? AND status = 'booked' "
                             "AND rental_date >= ?", (room_id, today)).fetchone()[0]
    return lessons_n, rentals_n


def update_room(conn, session, room_id, name=None, equipment_tags=None, kind=None, now=None):
    """編輯教室（v1.1.6）：名稱、設備標籤、類型。過去的課堂紀錄跟著顯示新名稱。"""
    now = begin(conn, session, "room_manage", now)
    room = row_or_error(conn, "SELECT * FROM rooms WHERE id = ? AND is_active = 1", (room_id,), "找不到教室")
    new = {"name": room["name"] if name is None else need(name, "教室名稱不可空白"),
           "equipment_tags": room["equipment_tags"] if equipment_tags is None else normalize_tags(equipment_tags),
           "kind": room["kind"] if kind is None else kind}
    if new["kind"] not in ROOM_KINDS:
        raise ValidationError("教室類型只能是一般教室或練團室")
    if new["name"] != room["name"] and conn.execute("SELECT 1 FROM rooms WHERE name = ? AND id != ?",
                                                    (new["name"], room_id)).fetchone():
        raise ValidationError("已經有同名的教室（包含已刪除的教室）")
    if new["kind"] == "lesson" and room["kind"] == "band" and _future_use(conn, room_id, now.date().isoformat())[1]:
        raise ValidationError(f"{room['name']} 還有未來的租借，不能改回一般教室")
    before = {k: room[k] for k in new}
    diff = {k: v for k, v in new.items() if before[k] != v}
    if "equipment_tags" in diff:            # 拿掉的設備，之後還有課要用就不能拿掉
        tags = set(new["equipment_tags"].split(","))
        used = {r[0]: r[1] for r in conn.execute(
            "SELECT i.required_tag, COUNT(*) FROM lessons l JOIN enrollments e ON e.id = l.enrollment_id "
            "JOIN course_types c ON c.id = e.course_type_id JOIN instruments i ON i.id = c.instrument_id "
            "WHERE l.room_id = ? AND l.status = 'scheduled' AND l.lesson_date >= ? AND i.required_tag IS NOT NULL "
            "GROUP BY i.required_tag", (room_id, now.date().isoformat())) if r[0] not in tags}
        if used:
            raise ValidationError("；".join(f"{room['name']} 之後還有 {n} 堂課需要「{EQUIPMENT.get(t, t)}」，不能取消勾選"
                                            for t, n in used.items()))
    if not diff:
        return False
    with transaction(conn):
        conn.execute("UPDATE rooms SET name = ?, equipment_tags = ?, kind = ? WHERE id = ?",
                     (new["name"], new["equipment_tags"], new["kind"], room_id))
        audit.log(conn, session.user_id, "room.update", "room", room_id, before={k: before[k] for k in diff},
                  after=diff, summary=f"修改教室：{room['name']}"
                  + (f" → {new['name']}" if "name" in diff else "")
                  + (f"（設備：{equipment_text(new['equipment_tags']) or '無'}）" if "equipment_tags" in diff else "")
                  + (f"（改為{ROOM_KINDS[new['kind']]}）" if "kind" in diff else ""), now=now)
    return True


def delete_room(conn, session, room_id, reason, now=None):
    """刪除教室（v1.1.6）：停用，不真的刪掉（過去的課堂、租借紀錄都還要顯示教室名稱）。
    之後還有已排的課或租借時不能刪，要先改到別間教室或取消。"""
    now = begin(conn, session, "room_manage", now)
    reason = need(reason, "請填寫刪除原因")
    room = row_or_error(conn, "SELECT * FROM rooms WHERE id = ? AND is_active = 1", (room_id,), "找不到教室")
    n_lessons, n_rentals = _future_use(conn, room_id, now.date().isoformat())
    if n_lessons or n_rentals:
        parts = ([f"{n_lessons} 堂已排的課"] if n_lessons else []) + ([f"{n_rentals} 筆租借"] if n_rentals else [])
        raise ValidationError(f"{room['name']} 之後還有{'、'.join(parts)}，請先調到別間教室或取消，再刪除")
    if conn.execute("SELECT COUNT(*) FROM rooms WHERE is_active = 1 AND kind = 'lesson'").fetchone()[0] <= 1 \
            and room["kind"] == "lesson":
        raise ValidationError("至少要保留一間一般教室")
    with transaction(conn):
        conn.execute("UPDATE rooms SET is_active = 0 WHERE id = ?", (room_id,))
        audit.log(conn, session.user_id, "room.delete", "room", room_id, before={"name": room["name"]},
                  after={"reason": reason}, summary=f"刪除教室：{room['name']}（原因：{reason}）", now=now)


def list_rooms(conn, kind=None):
    if kind:
        return conn.execute("SELECT * FROM rooms WHERE is_active = 1 AND kind = ? ORDER BY name", (kind,)).fetchall()
    return conn.execute("SELECT * FROM rooms WHERE is_active = 1 ORDER BY kind = 'band', name").fetchall()


# ---------- 報名 ----------

def create_enrollment(conn, session, student_id, course_type_id, teacher_id, now=None):
    now = begin(conn, session, "student_update", now)
    st = row_or_error(conn, "SELECT name FROM students WHERE id = ? AND archived_at IS NULL",
                      (student_id,), "找不到學生")
    t = row_or_error(conn, "SELECT name FROM teachers WHERE id = ? AND archived_at IS NULL",
                     (teacher_id,), "找不到老師")
    if not conn.execute("SELECT 1 FROM teacher_courses WHERE teacher_id = ? AND course_type_id = ?",
                        (teacher_id, course_type_id)).fetchone():
        raise ValidationError(f"{t['name']} 沒有教授 {course_label(conn, course_type_id)}")
    with transaction(conn):
        cur = conn.execute("INSERT INTO enrollments(student_id, course_type_id, teacher_id, created_at) "
                           "VALUES (?,?,?,?)", (student_id, course_type_id, teacher_id, clock.ts(now)))
        audit.log(conn, session.user_id, "enrollment.create", "enrollment", cur.lastrowid,
                  after={"student": st["name"], "course": course_label(conn, course_type_id),
                         "teacher": t["name"]}, now=now)
    return cur.lastrowid


def list_enrollments(conn, student_id=None, keyword="", exclude_on_leave=False):
    sql = ("SELECT e.*, s.name AS student, s.phone, t.name AS teacher, i.name AS instrument, c.level "
           "FROM enrollments e JOIN students s ON s.id = e.student_id JOIN teachers t ON t.id = e.teacher_id "
           "JOIN course_types c ON c.id = e.course_type_id JOIN instruments i ON i.id = c.instrument_id "
           "WHERE e.is_active = 1 AND s.archived_at IS NULL")
    params = []
    if student_id is not None:
        sql += " AND s.id = ?"
        params.append(student_id)
    if keyword:
        sql += " AND (s.name LIKE ? OR s.phone LIKE ?)"
        params += [f"%{keyword}%", f"%{keyword}"]
    if exclude_on_leave:
        sql += " AND s.on_leave_at IS NULL"
    return conn.execute(sql + " ORDER BY s.name, i.id, c.level", params).fetchall()


def enrollment_label(row):
    return f"{row['student']}｜{course_name(row['instrument'], row['level'])}｜{row['teacher']}"


def teachers_for_course(conn, course_type_id):
    return conn.execute("SELECT t.* FROM teachers t JOIN teacher_courses tc ON tc.teacher_id = t.id "
                        "WHERE tc.course_type_id = ? AND t.archived_at IS NULL ORDER BY t.name",
                        (course_type_id,)).fetchall()


def teacher_course_ids(conn, teacher_id):
    return [r[0] for r in conn.execute("SELECT course_type_id FROM teacher_courses WHERE teacher_id = ?",
                                       (teacher_id,))]


def update_teacher(conn, session, teacher_id, now=None, **changes):
    now = begin(conn, session, "teacher_update", now)
    bad = set(changes) - set(TEACHER_FIELDS)
    if bad:
        raise ValidationError(f"不可修改的欄位：{', '.join(bad)}")
    if "name" in changes:
        changes["name"] = need(changes["name"], "老師姓名不可空白")
    if changes.get("color") is not None and not re.fullmatch(r"#[0-9a-fA-F]{6}", changes["color"]):
        raise ValidationError("顏色格式應為 #RRGGBB")
    before = row_or_error(conn, "SELECT * FROM teachers WHERE id = ? AND archived_at IS NULL",
                          (teacher_id,), "找不到老師")
    with transaction(conn):
        for k, v in changes.items():
            conn.execute(f"UPDATE teachers SET {k} = ? WHERE id = ?", (v, teacher_id))
        audit.log(conn, session.user_id, "teacher.update", "teacher", teacher_id,
                  before={k: before[k] for k in changes}, after=changes, now=now)
