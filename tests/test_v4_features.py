"""v0.4：學生「休」、報表列印選項、老師顏色、Enter 確定、方塊重疊、今天表頭、午夜模式、授權工具。"""
import os
import unittest
from datetime import date, datetime

from scs import db
from scs.errors import ConflictError, ValidationError
from scs.reports import data, render
from scs.services import lessons, people, prefs
from tests.helpers import T0, Base

try:
    from PySide6.QtWidgets import QApplication
except ImportError:  # pragma: no cover
    QApplication = None


class TestOnLeave(Base):
    def test_on_leave_blocks_scheduling_and_hides_in_report(self):
        future = lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-03", "10:30", self.room_a, now=T0)
        with self.assertRaises(ValidationError):                 # 有未上的課：要選擇一併取消
            people.set_on_leave(self.conn, self.staff, self.student, "出國", now=T0)
        n = people.set_on_leave(self.conn, self.staff, self.student, "出國", cancel_future=True, now=T0)
        self.assertEqual(n, 1)
        self.assertEqual(self.status(future), "cancelled")
        with self.assertRaises(ConflictError) as e:
            lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-04", "10:30", self.room_a, now=T0)
        self.assertIn("休", str(e.exception.reasons))
        self.assertEqual(people.list_enrollments(self.conn, keyword="王", exclude_on_leave=True), [])
        rep = data.monthly_report(self.conn, 2026, 12, now=T0, student_scope="all")
        self.assertEqual(rep["student_stats"], [])                # 全部學生也不列「休」
        self.assertEqual(rep["on_leave_count"], 1)
        self.assertTrue(any(e["summary"].startswith("學生「休」：王小明（出國）") for e in rep["summary_events"]))
        self.assertEqual(len(people.search_students(self.conn, on_leave=True)), 1)
        self.assertEqual(len(people.search_students(self.conn, on_leave=False)), 0)
        people.resume_student(self.conn, self.staff, self.student, now=T0)
        lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-04", "10:30", self.room_a, now=T0)


class TestReportOptions(Base):
    def test_scope_and_sections(self):
        other = people.create_student(self.conn, self.staff, "沒排課的", "2012-05-01", now=T0)
        lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-03", "10:30", self.room_a, now=T0)
        only = data.monthly_report(self.conn, 2026, 12, now=T0)
        everyone = data.monthly_report(self.conn, 2026, 12, now=T0, student_scope="all")
        self.assertEqual([s["student"] for s in only["student_stats"]], ["王小明"])
        self.assertEqual(sorted(s["student"] for s in everyone["student_stats"]), sorted(["王小明", "沒排課的"]))
        html = render.monthly_html(only, sections={"students"})
        self.assertIn("一、學生堂數", html)                        # 只印一個區塊時重新編號
        self.assertNotIn("上課明細", html)
        self.assertNotIn("老師堂數", html)
        full = render.monthly_html(only)
        for _, title in render.SECTIONS:
            self.assertIn(title, full)
        self.assertTrue(other)


class TestTeacherColorAndPrefs(Base):
    def test_color(self):
        auto = people.teacher_colors(self.conn)[self.teacher]
        self.assertRegex(auto, r"^#[0-9a-f]{6}$")
        people.update_teacher(self.conn, self.admin, self.teacher, color="#123456", now=T0)
        self.assertEqual(people.teacher_colors(self.conn)[self.teacher], "#123456")
        with self.assertRaises(ValidationError):
            people.update_teacher(self.conn, self.admin, self.teacher, color="red", now=T0)

    def test_new_prefs(self):
        p = prefs.get_prefs(self.conn)
        self.assertEqual((p["theme"], p["chip_overlap"], p["teacher_border"]), ("light", 80, 1))
        self.assertIn("第三期", p["new_student_notice"])
        prefs.save_prefs(self.conn, self.admin, {"theme": "dark", "chip_overlap": 0}, now=T0)
        with self.assertRaises(ValidationError):
            prefs.save_prefs(self.conn, self.admin, {"theme": "pink"}, now=T0)

    def test_v4_columns_after_migration(self):
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(students)")}
        self.assertTrue({"on_leave_at", "on_leave_reason"} <= cols)
        self.assertIn("color", {r["name"] for r in self.conn.execute("PRAGMA table_info(teachers)")})
        self.assertEqual(self.conn.execute("SELECT version FROM schema_version").fetchone()[0], db.SCHEMA_VERSION)


class TestLicenseToolHelpers(unittest.TestCase):
    def test_status(self):
        from tools.license_gui import machine_ok, status_of
        reg = type("R", (), {"data": {}})()
        lic = {"revoked": False, "kind": "store"}
        self.assertEqual(status_of(lic, reg)[0], "維護中")
        lic["revoked"] = True
        self.assertEqual(status_of(lic, reg)[0], "已停止維護")
        reg.data["all_ended"] = True
        self.assertEqual(status_of({"revoked": False, "kind": "store"}, reg)[0], "已停止維護")
        self.assertEqual(status_of({"revoked": False, "kind": "key"}, reg)[0], "已停用（舊制）")
        self.assertTrue(machine_ok("abcd1234abcd1234"))
        self.assertFalse(machine_ok("abcd1234"))


@unittest.skipIf(QApplication is None, "未安裝 PySide6")
class TestV4Screens(Base):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def test_enter_key_confirms_forms(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from ui.people_pages import FormDialog, line
        name = line()
        d = FormDialog("新增", [("n", "姓名", name)])
        self.assertTrue(d.ok_button.isDefault())
        d.show()
        name.setFocus()
        QTest.keyClick(name, Qt.Key_Return)
        self.assertEqual(d.result(), FormDialog.Accepted)       # Enter = 確定，不是取消

    def test_overlap_stack_and_header(self):
        from ui.calendar_page import CalendarPage, StackCell
        s2 = people.create_student(self.conn, self.staff, "李小華", "2012-05-01", now=T0)
        e2 = people.create_enrollment(self.conn, self.staff, s2, self.guitar1, self.teacher, now=T0)
        from scs.services import payments
        payments.create_payment(self.conn, self.staff, e2, 1, now=T0)
        t2 = people.create_teacher(self.conn, self.admin, "林老師", [self.guitar1], now=T0)
        lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-03", "14:30", self.room_a, now=T0)
        lessons.schedule_lesson(self.conn, self.staff, e2, "2026-12-03", "14:30", self.room_p, teacher_id=t2, now=T0)
        page = CalendarPage(self.conn, lambda: self.staff)
        page.set_mode("week", date(2026, 12, 3))
        cell = page.table.cellWidget(lessons.slots(self.conn).index("14:30"), 3)
        self.assertIsInstance(cell, StackCell)
        self.assertEqual(len(cell.chips), 2)
        self.assertEqual(cell.needed_height(), cell.chip_h + 4)      # 左右排列：不增加高度
        cw, step = cell.layout_for(150)                              # 欄很窄：左右重疊，但不超過 80%
        self.assertLess(step, cw)
        self.assertGreaterEqual(step / cw, 0.2 - 1e-9)
        cw2, step2 = cell.layout_for(200)                            # 拉寬一點：重疊變少
        self.assertGreater(step2 / cw2, step / cw)
        cw3, step3 = cell.layout_for(600)                            # 夠寬：完全並排分開
        self.assertEqual(step3, cw3)
        borders = {c.styleSheet().split("border:")[1].split(";")[0] for c in cell.chips}
        self.assertEqual(len(borders), 2)                             # 不同老師不同外框顏色
        page.set_mode("week", date.today())
        self.assertEqual(page.table.horizontalHeader().highlight, date.today().weekday())
        prefs.save_prefs(self.conn, self.admin, {"chip_overlap": 0}, now=T0)
        page2 = CalendarPage(self.conn, lambda: self.staff)
        page2.set_mode("week", date(2026, 12, 3))
        cell2 = page2.table.cellWidget(lessons.slots(self.conn).index("14:30"), 3)
        cw, step = cell2.layout_for(150)                             # 0% = 永遠不重疊，只壓窄
        self.assertEqual(step, cw)

    def test_dark_mode_applies(self):
        from PySide6.QtGui import QPalette
        from ui.style import THEMES, apply_prefs
        p = prefs.get_prefs(self.conn)
        apply_prefs(self.app, dict(p, theme="dark"))
        self.assertEqual(self.app.palette().color(QPalette.Base).name(), THEMES["dark"]["solid"])
        apply_prefs(self.app, dict(p, theme="light"))
        self.assertEqual(self.app.palette().color(QPalette.Base).name(), "#ffffff")

    def test_student_page_on_leave_tag(self):
        from ui.people_pages import StudentsPage
        people.set_on_leave(self.conn, self.staff, self.student, "出國", now=T0)
        page = StudentsPage(self.conn, lambda: self.staff)
        self.assertEqual(page.table.item(0, 1).text(), "休")
        page.status_filter.setCurrentIndex(page.status_filter.findData(False))
        self.assertEqual(page.table.rowCount(), 0)


if __name__ == "__main__":
    unittest.main()
