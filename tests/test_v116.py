"""v1.1.6：新課程（爵士鼓、DAW、Hand Craft Guitar）、課程英文簡寫、學生性別與身分、生日必填、教室編輯與刪除。"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scs import db
from scs.errors import ConflictError, ValidationError
from scs.services import lessons, payments, people
from tests.helpers import T0, Base


class TestCourses(Base):
    def test_new_courses_seeded(self):
        names = {(r[0], r[1]) for r in self.conn.execute(
            "SELECT i.name, c.level FROM course_types c JOIN instruments i ON i.id = c.instrument_id")}
        for lv in (1, 2, 3):
            self.assertIn(("爵士鼓", lv), names)
        self.assertIn(("DAW", 1), names)
        self.assertIn(("Hand Craft Guitar", 1), names)
        self.assertNotIn(("DAW", 2), names)                 # 不分級
        self.assertNotIn(("Hand Craft Guitar", 2), names)

    def test_course_names_and_codes(self):
        self.assertEqual(people.course_name("電吉他", 2), "電吉他2級 EG2")
        self.assertEqual(people.course_name("Keyboard", 3), "Keyboard3級 KB3")
        self.assertEqual(people.course_name("爵士鼓", 1), "爵士鼓1級 DR1")
        self.assertEqual(people.course_name("DAW", 1), "DAW")
        self.assertEqual(people.course_name("Hand Craft Guitar", 1), "Hand Craft Guitar HCG")
        self.assertEqual(people.course_name("電吉他", 2, with_code=False), "電吉他2級")
        self.assertEqual(people.course_code("鋼琴", 1), "PN1")
        self.assertEqual(people.course_code("沒有簡寫的課", 1), "")
        self.assertEqual(people.course_label(self.conn, self.guitar1), "電吉他1級 EG1")

    def test_drums_prefer_drum_room_but_any_room_works(self):      # v1.1.10：設備不再限制排課
        drum1 = self.course("爵士鼓", 1)
        t = people.create_teacher(self.conn, self.admin, "鼓老師", [drum1], now=T0)
        enr = people.create_enrollment(self.conn, self.staff, self.student, drum1, t, now=T0)
        payments.create_payment(self.conn, self.staff, enr, 1, 3200, now=T0)
        people.update_room(self.conn, self.admin, self.room_p, equipment_tags="piano, Drum", now=T0)
        self.assertEqual([r["id"] for r in lessons.available_rooms(self.conn, enr, "2026-12-03", "10:30")],
                         [self.room_p, self.room_a])
        lessons.schedule_lesson(self.conn, self.staff, enr, "2026-12-03", "10:30", self.room_a, now=T0)

    def test_migrate_v7_adds_courses_and_student_columns(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "old.db"
            c = db.connect(path)
            new = ("爵士鼓", "DAW", "Hand Craft Guitar")
            c.execute(f"DELETE FROM course_types WHERE instrument_id IN (SELECT id FROM instruments WHERE name IN "
                      f"({','.join('?' * len(new))}))", new)
            c.execute(f"DELETE FROM instruments WHERE name IN ({','.join('?' * len(new))})", new)
            c.execute("UPDATE schema_version SET version = 7")
            c.close()
            c = db.connect(path)
            try:
                self.assertEqual(c.execute("SELECT version FROM schema_version").fetchone()[0], db.SCHEMA_VERSION)
                self.assertEqual(c.execute("SELECT COUNT(*) FROM course_types c JOIN instruments i "
                                           "ON i.id = c.instrument_id WHERE i.name IN (?,?,?)", new).fetchone()[0], 5)
                cols = {r["name"] for r in c.execute("PRAGMA table_info(students)")}
                self.assertTrue({"gender", "student_type", "club_name"} <= cols)
            finally:
                c.close()


class TestStudents(Base):
    def test_birthday_required_and_checked(self):
        with self.assertRaisesRegex(ValidationError, "生日"):
            people.create_student(self.conn, self.staff, "沒生日", now=T0)
        with self.assertRaisesRegex(ValidationError, "未來"):
            people.create_student(self.conn, self.staff, "未來人", "2030-01-01", now=T0)
        with self.assertRaisesRegex(ValidationError, "格式"):
            people.create_student(self.conn, self.staff, "亂打", "2012/5/1", now=T0)
        with self.assertRaisesRegex(ValidationError, "生日"):
            people.update_student(self.conn, self.staff, self.student, birthday="", now=T0)
        people.update_student(self.conn, self.staff, self.student, phone="0911000000", now=T0)   # 不動生日可以

    def test_parse_birthday(self):
        for text in ("2012-05-01", "2012/5/1", "2012.5.1", " 20120501 "):
            self.assertEqual(people.parse_birthday(text, T0.date()), "2012-05-01")
        for text in ("", None, "2012", "2012-02-30", "2030-01-01", "0101-05-01", "五月一日"):
            self.assertIsNone(people.parse_birthday(text, T0.date()))

    def test_gender_and_type(self):
        sid = people.create_student(self.conn, self.staff, "社團生", "2008-03-03", gender="F", student_type="club",
                                    club_name=" 建中吉他社 ", now=T0)
        row = self.conn.execute("SELECT * FROM students WHERE id = ?", (sid,)).fetchone()
        self.assertEqual((row["gender"], row["student_type"], row["club_name"]), ("F", "club", "建中吉他社"))
        self.assertEqual(people.student_kind_text(row), "社團學生（建中吉他社）")
        self.assertEqual([r["id"] for r in people.search_students(self.conn, "吉他社")], [sid])
        with self.assertRaisesRegex(ValidationError, "社團名稱"):
            people.create_student(self.conn, self.staff, "x", "2008-03-03", student_type="club", now=T0)
        with self.assertRaisesRegex(ValidationError, "性別"):
            people.create_student(self.conn, self.staff, "x", "2008-03-03", gender="Z", now=T0)
        people.update_student(self.conn, self.staff, sid, student_type="adult", now=T0)
        row = self.conn.execute("SELECT * FROM students WHERE id = ?", (sid,)).fetchone()
        self.assertEqual((row["student_type"], row["club_name"]), ("adult", ""))          # 社團名稱清掉
        self.assertEqual(people.student_kind_text(row), "社會人士")
        old = self.conn.execute("SELECT * FROM students WHERE id = ?", (self.student,)).fetchone()
        self.assertEqual((old["gender"], people.student_kind_text(old)), (None, "一般學生"))


class TestRooms(Base):
    def test_edit_room(self):
        self.assertTrue(people.update_room(self.conn, self.admin, self.room_a, name="A 大教室",
                                           equipment_tags="Amp， DRUM、amp", now=T0))
        r = self.conn.execute("SELECT * FROM rooms WHERE id = ?", (self.room_a,)).fetchone()
        self.assertEqual((r["name"], r["equipment_tags"]), ("A 大教室", "amp,drum"))
        self.assertFalse(people.update_room(self.conn, self.admin, self.room_a, name="A 大教室", now=T0))
        with self.assertRaisesRegex(ValidationError, "同名"):
            people.update_room(self.conn, self.admin, self.room_a, name="鋼琴教室", now=T0)
        from scs.errors import PermissionDenied
        with self.assertRaises(PermissionDenied):
            people.update_room(self.conn, self.staff, self.room_a, name="職員改的", now=T0)

    def test_equipment_can_change_even_with_lessons(self):      # v1.1.10：設備不再綁定上課
        e = people.create_enrollment(self.conn, self.staff, self.student, self.piano1, self.teacher, now=T0)
        payments.create_payment(self.conn, self.staff, e, 1, 3200, now=T0)
        lessons.schedule_lesson(self.conn, self.staff, e, "2026-12-03", "10:30", self.room_p, now=T0)
        self.assertTrue(people.update_room(self.conn, self.admin, self.room_p, equipment_tags="", now=T0))
        people.update_room(self.conn, self.admin, self.room_p, equipment_tags="piano,amp", now=T0)

    def test_delete_room_rules_and_restore(self):
        lid = lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-03", "10:30", self.room_a, now=T0)
        with self.assertRaisesRegex(ValidationError, "1 堂已排的課"):
            people.delete_room(self.conn, self.admin, self.room_a, "裝潢", now=T0)
        lessons.cancel_lesson(self.conn, self.staff, lid, "測試", now=T0)
        with self.assertRaisesRegex(ValidationError, "原因"):
            people.delete_room(self.conn, self.admin, self.room_a, " ", now=T0)
        people.delete_room(self.conn, self.admin, self.room_a, "改成倉庫", now=T0)
        self.assertNotIn(self.room_a, [r["id"] for r in people.list_rooms(self.conn)])
        name = self.conn.execute("SELECT r.name FROM lessons l JOIN rooms r ON r.id = l.room_id WHERE l.id = ?",
                                 (lid,)).fetchone()[0]
        self.assertEqual(name, "A 教室")                                        # 過去的紀錄照常顯示名稱
        with self.assertRaisesRegex(ValidationError, "至少要保留"):
            people.delete_room(self.conn, self.admin, self.room_p, "x", now=T0)
        again = people.create_room(self.conn, self.admin, "A 教室", "amp", now=T0)    # 同名：重新啟用
        self.assertEqual(again, self.room_a)
        self.assertIn(self.room_a, [r["id"] for r in people.list_rooms(self.conn)])


@unittest.skipUnless(os.environ.get("QT_QPA_PLATFORM") == "offscreen", "需要 offscreen Qt")
class TestUi116(Base):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_student_form_fields(self):
        from PySide6.QtWidgets import QDialog, QLineEdit
        from ui import people_pages
        page = people_pages.StudentsPage(self.conn, lambda: self.staff)
        self.assertEqual(page.table.horizontalHeaderItem(3).text(), "身分")

        def fake_exec(dlg):
            bd = dlg.w["birthday"].findChild(QLineEdit)
            dlg.w["told"].setChecked(True)
            self.assertFalse(dlg.ok_button.isEnabled())                       # 沒填生日不能按確定
            bd.setText("2012/13/1")
            self.assertFalse(dlg.ok_button.isEnabled())
            bd.setText("20120501")
            self.assertTrue(dlg.ok_button.isEnabled())
            dlg.w["told"].setChecked(False)
            self.assertFalse(dlg.ok_button.isEnabled())                       # 還是要勾「已告知」
            dlg.w["name"].setText("新同學")
            dlg.w["gender"].setCurrentIndex(dlg.w["gender"].findData("M"))
            dlg.w["kind"].setCurrentIndex(dlg.w["kind"].findData("club"))
            self.assertTrue(dlg.w["club"].isEnabled())
            dlg.w["club"].setText("熱音社")
            return QDialog.Accepted
        with mock.patch.object(people_pages.FormDialog, "exec", fake_exec):
            v = page._student_form("新增學生")
        self.assertEqual((v["gender"], v["student_type"], v["club_name"]), ("M", "club", "熱音社"))
        self.assertEqual(v["birthday"], "2012-05-01")

    def test_room_edit_dialog(self):
        from PySide6.QtWidgets import QDialog
        from ui import admin_page, people_pages
        people.update_room(self.conn, self.admin, self.room_a, equipment_tags="amp,stage", now=T0)   # 舊的自訂標籤
        page = admin_page.AdminPage(self.conn, lambda: self.admin)
        page.rooms.selectRow([r["id"] for r in page.room_rows].index(self.room_a))

        def fake_exec(dlg):
            boxes = dlg.w["t"].boxes                         # 設備用勾選的
            self.assertEqual([k for k, b in boxes.items() if b.isChecked()], ["amp", "stage"])
            self.assertEqual(boxes["drum"].text(), "鼓組")
            boxes["drum"].setChecked(True)
            return QDialog.Accepted
        with mock.patch.object(people_pages.FormDialog, "exec", fake_exec), mock.patch("ui.alerts.info"):
            page.edit_room()
        tags = self.conn.execute("SELECT equipment_tags FROM rooms WHERE id = ?", (self.room_a,)).fetchone()[0]
        self.assertEqual(tags, "drum,amp,stage")                                 # 自訂標籤沒有遺失
        self.assertIn("鼓組、音箱、stage", [page.rooms.item(i, 2).text() for i in range(page.rooms.rowCount())])
        with mock.patch("ui.alerts.ask_reason", return_value="改倉庫"), mock.patch("ui.alerts.info"):
            page.rooms.selectRow([r["id"] for r in page.room_rows].index(self.room_a))
            page.delete_room()
        self.assertNotIn(self.room_a, [r["id"] for r in page.room_rows])


if __name__ == "__main__":
    unittest.main()
