"""畫面冒煙測試：每個頁面都能建立與切換（需要 PySide6，沒有就略過）。"""
import os
import tempfile
import unittest

try:
    from PySide6.QtWidgets import QApplication
except ImportError:  # pragma: no cover
    QApplication = None

from tests.helpers import Base


@unittest.skipIf(QApplication is None, "未安裝 PySide6")
class TestUISmoke(Base):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def test_pages_build_and_switch(self):
        from ui.main_window import ActivityFilter, MainWindow
        w = MainWindow(self.conn, self.admin, ActivityFilter())
        for i in range(w.nav.count()):
            w.nav.setCurrentRow(i)
            self.app.processEvents()
        w.pages[1][1].set_mode("month")
        self.app.processEvents()
        self.assertEqual(w.nav.count(), 8)          # 首頁 日曆 交接事項 學生 老師 報表 設定 系統管理
        w.close()

    def test_staff_has_no_admin_page(self):
        from ui.main_window import ActivityFilter, MainWindow
        w = MainWindow(self.conn, self.staff, ActivityFilter())
        self.assertNotIn("系統管理", [w.nav.item(i).text() for i in range(w.nav.count())])
        w.close()

    def test_pdf_export(self):
        from scs.reports import data, render
        from ui.pdf import html_to_pdf
        rep = data.monthly_report(self.conn, 2026, 12, generated_by="測試")
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "m.pdf")
            html_to_pdf(render.monthly_html(rep), p, landscape=True)
            with open(p, "rb") as f:
                self.assertEqual(f.read(5), b"%PDF-")


@unittest.skipIf(QApplication is None, "未安裝 PySide6")
class TestScheduleDialog(Base):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def test_new_lesson_dialog_lists_rooms_and_saves(self):
        from datetime import date
        from unittest import mock
        from ui.schedule_dialog import ScheduleDialog
        d = ScheduleDialog(self.conn, self.staff, "new", day=date(2026, 12, 3), slot="14:30")
        self.assertEqual(d.enrollment.count(), 1)
        self.assertEqual(d.room.itemData(0), self.room_a)          # 電吉他課不列鋼琴以外限制，A 教室在最前
        with mock.patch("ui.alerts.confirm", return_value=True):
            d.save()
        self.assertIsNotNone(d.result_lesson_id)

    def test_no_rooms_message(self):
        from datetime import date
        from ui.schedule_dialog import ScheduleDialog
        self.conn.execute("UPDATE rooms SET is_active = 0")
        d = ScheduleDialog(self.conn, self.staff, "new", day=date(2026, 12, 3), slot="14:30")
        self.assertIn("還沒有任何教室", d.info.text())

    def test_edit_and_makeup_dialogs_open(self):
        from datetime import date
        from scs.services import lessons
        from ui.lesson_dialog import load_lesson
        from ui.schedule_dialog import ScheduleDialog
        from tests.helpers import T0
        lid = lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-03", "14:30", self.room_a, now=T0)
        d = ScheduleDialog(self.conn, self.staff, "edit", load_lesson(self.conn, lid))
        self.assertGreater(d.room.count(), 0)
