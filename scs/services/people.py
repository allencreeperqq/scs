"""學生、老師、教室、報名（建檔）。"""
from datetime import date

from .. import audit, clock
from ..db import transaction
from ..errors import ValidationError
from ._base import begin, need, row_or_error

STUDENT_FIELDS = ("name", "birthday", "phone", "contact", "guardian", "note")
TEACHER_FIELDS = ("name", "phone", "contact", "hourly_rate", "note")


def age(birthday, today=None):
    if not birthday:
        return None
    b, t = date.fromisoformat(birthday), today or date.today()
    return t.year - b.year - ((t.month, t.day) < (b.month, b.day))


def course_label(conn, course_type_id):
    r = conn.execute("SELECT i.name, c.level FROM course_types c JOIN instruments i ON i.id = c.instrument_id "
                     "WHERE c.id = ?", (course_type_id,)).fetchone()
    return f"{r['name']}{'一二三'[r['level'] - 1]}級" if r else "?"


def list_course_types(conn):
    return conn.execute(
        "SELECT c.id, i.name AS instrument, c.level FROM course_types c "
        "JOIN instruments i ON i.id = c.instrument_id WHERE c.is_active = 1 ORDER BY i.id, c.level").fetchall()


# ---------- 學生 ----------

def create_student(conn, session, name, birthday=None, phone="", contact="", guardian="", note="", now=None):
    now = begin(conn, session, "student_create", now)
    name = need(name, "學生姓名不可空白")
    if birthday:
        date.fromisoformat(birthday)
    with transaction(conn):
        cur = conn.execute(
            "INSERT INTO students(name, birthday, phone, contact, guardian, note, created_at, created_by)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (name, birthday, phone, contact, guardian, note, clock.ts(now), session.user_id))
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


def search_students(conn, keyword="", include_archived=False, limit=200):
    sql = "SELECT * FROM students WHERE 1=1"
    params = []
    if not include_archived:
        sql += " AND archived_at IS NULL"
    if keyword:
        sql += " AND (name LIKE ? OR phone LIKE ?)"
        params += [f"%{keyword}%", f"%{keyword}"]
    sql += " ORDER BY name LIMIT ?"
    return conn.execute(sql, params + [limit]).fetchall()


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


def list_teachers(conn, include_archived=False):
    sql = "SELECT * FROM teachers" + ("" if include_archived else " WHERE archived_at IS NULL")
    return conn.execute(sql + " ORDER BY name").fetchall()


# ---------- 教室 ----------

ROOM_KINDS = {"lesson": "一般教室", "band": "練團室"}


def create_room(conn, session, name, equipment_tags="", now=None, kind="lesson"):
    now = begin(conn, session, "room_manage", now)
    name = need(name, "教室名稱不可空白")
    if kind not in ROOM_KINDS:
        raise ValidationError("教室類型只能是一般教室或練團室")
    if conn.execute("SELECT 1 FROM rooms WHERE name = ?", (name,)).fetchone():
        raise ValidationError("已經有同名的教室")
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


def list_enrollments(conn, student_id=None, keyword=""):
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
    return conn.execute(sql + " ORDER BY s.name, i.id, c.level", params).fetchall()


def enrollment_label(row):
    return f"{row['student']}｜{row['instrument']}{'一二三'[row['level'] - 1]}級｜{row['teacher']}"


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
    before = row_or_error(conn, "SELECT * FROM teachers WHERE id = ? AND archived_at IS NULL",
                          (teacher_id,), "找不到老師")
    with transaction(conn):
        for k, v in changes.items():
            conn.execute(f"UPDATE teachers SET {k} = ? WHERE id = ?", (v, teacher_id))
        audit.log(conn, session.user_id, "teacher.update", "teacher", teacher_id,
                  before={k: before[k] for k in changes}, after=changes, now=now)
