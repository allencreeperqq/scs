"""v1.1.4：效能（批次計算、索引、延後建立頁面）、延長天數可選與批次核准、首頁版面、視窗大小。"""
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

from scs import backup, db
from scs.errors import AuthError, ValidationError
from scs.services import leave, lessons, payments, people
from tests.helpers import ADMIN_PW, STAFF_PW, T0, Base


class TestBatchBalances(Base):
    def test_summaries_match_single_and_include_students_without_payments(self):
        other = people.create_student(self.conn, self.staff, "李小華", "2012-05-01", "0922333444", now=T0)
        enr2 = people.create_enrollment(self.conn, self.staff, other, self.piano1, self.teacher, now=T0)
        payments.create_payment(self.conn, self.staff, enr2, 2, 6000, now=T0)
        none = people.create_student(self.conn, self.staff, "沒繳費", "2012-05-01", "", now=T0)
        today = T0.date()
        many = payments.student_summaries(self.conn, today)
        for sid in (self.student, other, none):
            self.assertEqual(many[sid], payments.student_summary(self.conn, sid, today))
        self.assertEqual(many[other]["remaining"], 8)
        self.assertEqual(many[none]["remaining"], 0)
        self.assertIsNone(many[none]["next_expiry"])

    def test_balance_counts_approved_extensions_only(self):
        xid = leave.request_extension(self.conn, self.staff, self.pay, "學生生病／受傷", now=T0, days=14)
        base = self.bal().valid_until
        leave.decide_extension(self.conn, self.admin, xid, True, ADMIN_PW, now=T0)
        self.assertEqual(self.bal().valid_until, base + timedelta(days=14))
        leave.request_extension(self.conn, self.staff, self.pay, "家庭因素", now=T0, days=30)    # 待核准不算
        self.assertEqual(self.bal().valid_until, base + timedelta(days=14))

    def test_balance_unknown_payment(self):
        with self.assertRaises(ValidationError):
            payments.balance(self.conn, 99999, T0.date())

    def test_log_expired_only_checks_past_base_dates_and_respects_extension(self):
        until = self.bal().valid_until
        later = datetime.combine(until + timedelta(days=1), T0.time())
        xid = leave.request_extension(self.conn, self.staff, self.pay, "家庭因素", now=T0, days=7)
        leave.decide_extension(self.conn, self.admin, xid, True, ADMIN_PW, now=T0)
        self.assertEqual(payments.log_expired_payments(self.conn, later), 0)       # 延長後還沒到期
        self.assertEqual(payments.log_expired_payments(self.conn, later + timedelta(days=7)), 1)
        self.assertEqual(payments.log_expired_payments(self.conn, later + timedelta(days=8)), 0)   # 只寫一次

    def test_indexes_exist(self):
        names = {r[0] for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
        for ix in ("ix_enrollments_student", "ix_payments_enrollment", "ix_lessons_enrollment",
                   "ix_extensions_payment"):
            self.assertIn(ix, names)

    def test_slot_end(self):
        self.assertEqual(lessons.slot_end("09:30"), "10:30")
        self.assertEqual(lessons.slot_end("19:30"), "20:30")
        self.assertEqual(lessons.slot_end("23:30"), "00:30")


class TestExtensions(Base):
    def test_day_choices(self):
        with self.assertRaisesRegex(ValidationError, "天數"):
            leave.request_extension(self.conn, self.staff, self.pay, "家庭因素", now=T0, days=10)
        xid = leave.request_extension(self.conn, self.staff, self.pay, "家庭因素", now=T0, days=21)
        self.assertEqual(self.conn.execute("SELECT days FROM payment_extensions WHERE id = ?", (xid,)).fetchone()[0], 21)

    def _two_requests(self):
        other = people.create_student(self.conn, self.staff, "李小華", "2012-05-01", "", now=T0)
        enr2 = people.create_enrollment(self.conn, self.staff, other, self.piano1, self.teacher, now=T0)
        pay2 = payments.create_payment(self.conn, self.staff, enr2, 1, 3200, now=T0)
        a = leave.request_extension(self.conn, self.staff, self.pay, "家庭因素", now=T0, days=7)
        b = leave.request_extension(self.conn, self.staff, pay2, "學生出國／遠行", now=T0, days=30)
        return a, b, pay2

    def test_batch_approve_one_password_each_audited(self):
        a, b, pay2 = self._two_requests()
        before = payments.balance(self.conn, pay2, T0.date()).valid_until
        with self.assertRaises(AuthError):
            leave.decide_extensions(self.conn, self.admin, [a, b], True, "wrong", now=T0)
        leave.decide_extensions(self.conn, self.admin, [a, b], True, ADMIN_PW, now=T0)
        self.assertEqual(payments.balance(self.conn, pay2, T0.date()).valid_until, before + timedelta(days=30))
        self.assertEqual(leave.pending_extensions(self.conn), [])
        acts = [r[0] for r in self.conn.execute("SELECT action FROM audit_logs WHERE action = 'extension.approved'")]
        self.assertEqual(len(acts), 2)

    def test_batch_all_or_nothing(self):
        a, b, _ = self._two_requests()
        leave.decide_extension(self.conn, self.admin, b, False, ADMIN_PW, now=T0)        # b 已被別人處理
        with self.assertRaisesRegex(ValidationError, "已經被別人處理"):
            leave.decide_extensions(self.conn, self.admin, [a, b], True, ADMIN_PW, now=T0)
        self.assertEqual([x["id"] for x in leave.pending_extensions(self.conn)], [a])   # a 沒有被寫入

    def test_staff_cannot_decide(self):
        a, b, _ = self._two_requests()
        from scs.errors import PermissionDenied
        with self.assertRaises(PermissionDenied):
            leave.decide_extensions(self.conn, self.staff, [a], True, STAFF_PW, now=T0)

    def test_empty_selection(self):
        with self.assertRaisesRegex(ValidationError, "勾選"):
            leave.decide_extensions(self.conn, self.admin, [], True, ADMIN_PW, now=T0)


class TestTrial(Base):
    def test_trial_one_lesson_used_first_and_marked(self):
        trial = payments.create_trial(self.conn, self.staff, self.enr, 500, now=T0)      # 和期數同一天
        self.assertEqual(payments.balance(self.conn, trial, T0.date()).total, 1)
        lid = lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-03", "14:30", self.room_a, now=T0)
        row = self.conn.execute("SELECT payment_id FROM lessons WHERE id = ?", (lid,)).fetchone()
        self.assertEqual(row[0], trial)                                     # 先用體驗課
        r = lessons.lessons_between(self.conn, "2026-12-03", "2026-12-03")[0]
        self.assertEqual(r["pay_kind"], "trial")
        lid2 = lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-04", "14:30", self.room_a, now=T0)
        self.assertEqual(self.conn.execute("SELECT payment_id FROM lessons WHERE id = ?", (lid2,)).fetchone()[0],
                         self.pay)                                          # 體驗課只有 1 堂
        with self.assertRaisesRegex(ValidationError, "體驗課"):
            payments.create_trial(self.conn, self.staff, self.enr, 0, now=T0)

    @unittest.skipUnless(os.environ.get("QT_QPA_PLATFORM") == "offscreen", "需要 offscreen Qt")
    def test_calendar_chip_marks_trial(self):
        from PySide6.QtWidgets import QApplication
        QApplication.instance() or QApplication([])
        from ui.calendar_page import LessonChip
        payments.create_trial(self.conn, self.staff, self.enr, 0, now=T0)
        lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-03", "14:30", self.room_a, now=T0)
        r = lessons.lessons_between(self.conn, "2026-12-03", "2026-12-03")[0]
        self.assertTrue(LessonChip(r).text().startswith("【體驗】王小明"))


class TestBackupSpace(unittest.TestCase):
    def test_check_space(self):
        with tempfile.TemporaryDirectory() as d:
            Usage = type("U", (), {})
            u = Usage()
            u.free = 100 * 1024 * 1024
            with mock.patch("shutil.disk_usage", return_value=u):
                self.assertIsNone(backup.check_space(Path(d) / "sub" / "dir", 1024 * 1024))
                self.assertIn("偏低", backup.check_space(d, 30 * 1024 * 1024))
                with self.assertRaisesRegex(OSError, "不足"):
                    backup.check_space(d, 60 * 1024 * 1024)

    def test_run_daily_keeps_30_and_reports_low_space(self):
        with tempfile.TemporaryDirectory() as d:
            conn = db.connect(Path(d) / "scs.db")
            try:
                u = type("U", (), {})()
                u.free = backup.backup_size(conn) * 3
                with mock.patch("shutil.disk_usage", return_value=u):
                    path, err = backup.run_daily(conn, 30, "", T0)
                self.assertTrue(path.exists())
                self.assertIn("偏低", err)
                self.assertIn("偏低", backup.status(conn, T0)["error"])
            finally:
                conn.close()


@unittest.skipUnless(os.environ.get("QT_QPA_PLATFORM") == "offscreen", "需要 offscreen Qt")
class TestUi(Base):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def window(self, session):
        from ui.main_window import ActivityFilter, MainWindow
        return MainWindow(self.conn, session, ActivityFilter())

    def test_pages_built_on_first_visit(self):
        w = self.window(self.admin)
        self.assertIn(0, w.pages.built)                     # 首頁一開始就建立
        self.assertNotIn(3, w.pages.built)                  # 學生頁還沒建立
        self.assertEqual(w.page_names()[3], "學生")
        w.nav.setCurrentRow(3)
        self.assertIn(3, w.pages.built)
        from ui.people_pages import StudentsPage
        self.assertIsInstance(w.pages.built_page(3), StudentsPage)
        self.assertIs(dict(w.pages)["學生"], w.pages.built_page(3))
        w.goto_admin_tab("教室與時段")
        self.assertEqual(w.page_names()[w.nav.currentRow()], "系統管理")
        w.close()

    def test_tall_page_scrolls_instead_of_growing_window(self):
        w = self.window(self.admin)
        w.resize(1200, 600)
        w.show()
        for i in range(len(w.pages)):
            w.nav.setCurrentRow(i)
            self.app.processEvents()
        self.assertLessEqual(w.height(), 600)
        w.close()

    def test_dashboard_batch_checkbox(self):
        from PySide6.QtCore import Qt
        a = leave.request_extension(self.conn, self.staff, self.pay, "家庭因素", now=T0, days=7)
        w = self.window(self.admin)
        dash = w.pages.built_page(0)
        dash.refresh()
        self.assertEqual(dash.checked_extensions(), [])
        dash.check_all(True)
        self.assertEqual(dash.checked_extensions(), [a])
        dash.toggle_row(0)
        self.assertEqual(dash.checked_extensions(), [])
        with mock.patch("ui.alerts.confirm_critical", return_value=ADMIN_PW), mock.patch("ui.alerts.info"):
            dash.check_all(True)
            dash.decide_checked(True)
        self.assertEqual(leave.pending_extensions(self.conn), [])
        w.close()

    def test_students_page_limit_message(self):
        from ui import people_pages
        with mock.patch.object(people_pages, "STUDENT_LIST_LIMIT", 1):
            people.create_student(self.conn, self.staff, "第二位", "2012-05-01", "", now=T0)
            p = people_pages.StudentsPage(self.conn, lambda: self.staff)
            self.assertEqual(len(p.rows), 1)
            self.assertIn("只顯示前 1 人", p.count.text())

    def test_fit_window_shrinks_to_screen(self):
        from PySide6.QtWidgets import QDialog
        from ui.util import fit_window
        d = QDialog()
        avail = d.screen().availableGeometry()
        d.resize(avail.width() + 500, avail.height() + 500)
        self.assertTrue(fit_window(d))
        self.assertLessEqual(d.width(), avail.width())
        self.assertLessEqual(d.height(), avail.height())


if __name__ == "__main__":
    unittest.main()
