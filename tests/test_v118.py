"""v1.1.8：報名編輯與刪除、退款申請（只有最高管理員核准）、依老師篩選學生、更新說明視窗與公告檢查。"""
import os
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

import scs
from scs import auth, db, release_notes
from scs.errors import AuthError, PermissionDenied, ValidationError
from scs.reports import data, render
from scs.services import attendance, enrollments, leave, lessons, payments, people
from tests.helpers import ADMIN_PW, STAFF_PW, T0, Base
from tools import check_notes

D = "2026-12-03"


class TestEnrollment(Base):
    def setUp(self):
        super().setUp()
        self.new = people.create_enrollment(self.conn, self.staff, self.student, self.piano1, self.teacher, now=T0)

    def active(self, eid):
        return self.conn.execute("SELECT is_active FROM enrollments WHERE id = ?", (eid,)).fetchone()[0]

    def test_unpaid_can_be_deleted_directly(self):
        enrollments.delete_enrollment(self.conn, self.staff, self.new, now=T0)
        self.assertEqual(self.active(self.new), 0)
        self.assertNotIn(self.new, [e["id"] for e in people.list_enrollments(self.conn, self.student)])
        with self.assertRaises(ValidationError):
            enrollments.delete_enrollment(self.conn, self.staff, self.new, now=T0)

    def test_paid_cannot_be_deleted_directly(self):
        with self.assertRaisesRegex(ValidationError, "申請退款"):
            enrollments.delete_enrollment(self.conn, self.staff, self.enr, now=T0)
        payments.void_payment(self.conn, self.admin, self.pay, "打錯", ADMIN_PW, now=T0)
        enrollments.delete_enrollment(self.conn, self.staff, self.enr, now=T0)         # 沖銷後等於沒繳費

    def test_edit(self):
        g2 = self.course("電吉他", 2)
        other = people.create_teacher(self.conn, self.staff, "林老師", [self.guitar1, g2], now=T0)
        self.assertEqual(enrollments.update_enrollment(self.conn, self.staff, self.new, g2, other, now=T0), 0)
        self.assertIsNone(enrollments.update_enrollment(self.conn, self.staff, self.new, g2, other, now=T0))
        with self.assertRaisesRegex(ValidationError, "沒有教授"):
            enrollments.update_enrollment(self.conn, self.staff, self.new, self.piano1, other, now=T0)
        with self.assertRaisesRegex(ValidationError, "不能改課程"):
            enrollments.update_enrollment(self.conn, self.staff, self.enr, g2, other, now=T0)
        lessons.schedule_lesson(self.conn, self.staff, self.enr, D, "10:30", self.room_a, now=T0)
        self.assertEqual(enrollments.update_enrollment(self.conn, self.staff, self.enr, self.guitar1, other, now=T0), 1)
        self.assertEqual(self.conn.execute("SELECT teacher_id FROM lessons").fetchone()[0], self.teacher)  # 已排的課不變


class TestRefund(Base):
    def ask(self, **kw):
        return enrollments.request_refund(self.conn, self.staff, self.pay, "報名錯誤／重複報名", now=T0,
                                          **{"amount": 3200, **kw})

    def test_only_root_decides(self):
        rid = self.ask()
        mgr = auth.Session(self.staff.user_id, "m", "M", "manager")
        for s in (self.staff, mgr):
            with self.assertRaises(PermissionDenied):
                enrollments.decide_refunds(self.conn, s, [rid], True, STAFF_PW, now=T0)
        with self.assertRaises(AuthError):
            enrollments.decide_refunds(self.conn, self.admin, [rid], True, "wrong-password", now=T0)
        self.assertEqual(len(enrollments.pending_refunds(self.conn)), 1)

    def test_request_rules(self):
        with self.assertRaisesRegex(ValidationError, "說明"):
            enrollments.request_refund(self.conn, self.staff, self.pay, "其他", "  ", 100, now=T0)
        with self.assertRaisesRegex(ValidationError, "選擇退款原因"):
            enrollments.request_refund(self.conn, self.staff, self.pay, None, amount=100, now=T0)
        for bad in (-1, 3201, 10.5):
            with self.assertRaisesRegex(ValidationError, "退款金額"):
                self.ask(amount=bad)
        self.ask()
        with self.assertRaisesRegex(ValidationError, "等待核准"):
            self.ask()
        with self.assertRaisesRegex(ValidationError, "退款申請"):
            payments.void_payment(self.conn, self.admin, self.pay, "x", ADMIN_PW, now=T0)

    def test_approve(self):
        lid = lessons.schedule_lesson(self.conn, self.staff, self.enr, D, "10:30", self.room_a, now=T0)
        leave.request_extension(self.conn, self.staff, self.pay, "家庭因素", now=T0)
        rid = self.ask()
        self.assertEqual(self.status(lid), "scheduled")                         # 核准前一切照舊
        enrollments.decide_refunds(self.conn, self.admin, [rid], True, ADMIN_PW, now=T0)
        self.assertEqual(self.status(lid), "cancelled")
        self.assertEqual(len(lessons.pending_notifications(self.conn)), 2)
        self.assertEqual((self.bal().remaining, self.bal().forfeited), (0, 0))
        self.assertEqual(self.bal(date(2027, 6, 1)).forfeited, 0)               # 到期後也不算作廢
        self.assertEqual(leave.pending_extensions(self.conn), [])
        self.assertEqual(people.list_enrollments(self.conn, self.student), [])
        with self.assertRaisesRegex(ValidationError, "已經退款"):
            self.ask()
        with self.assertRaisesRegex(ValidationError, "已經退款"):
            leave.request_extension(self.conn, self.staff, self.pay, "家庭因素", now=T0)
        with self.assertRaises(ValidationError):
            enrollments.decide_refunds(self.conn, self.admin, [rid], True, ADMIN_PW, now=T0)

    def test_reject_changes_nothing(self):
        rid = self.ask()
        enrollments.decide_refunds(self.conn, self.admin, [rid], False, ADMIN_PW, now=T0)
        self.assertEqual(self.bal().remaining, 4)
        self.assertEqual(len(people.list_enrollments(self.conn, self.student)), 1)
        self.ask()                                                             # 可以重新申請

    def test_partial_use(self):
        lid = lessons.schedule_lesson(self.conn, self.staff, self.enr, D, "10:30", self.room_a, now=T0)
        after = datetime(2026, 12, 3, 12, 0)
        rid = enrollments.request_refund(self.conn, self.staff, self.pay, "學生不再上課", amount=2400, now=after)
        with self.assertRaisesRegex(ValidationError, "還沒處理完"):                # 上過的課要先簽到或標記
            enrollments.decide_refunds(self.conn, self.admin, [rid], True, ADMIN_PW, now=after)
        for party in ("student", "teacher"):
            attendance.check_in(self.conn, self.staff, lid, party, now=after)
        self.assertEqual(enrollments.suggested_refund(self.conn, self.pay, after.date()), 2400)
        enrollments.decide_refunds(self.conn, self.admin, [rid], True, ADMIN_PW, now=after)
        self.assertEqual((self.bal().completed, self.bal().remaining), (1, 0))

    def test_other_payment_keeps_enrollment(self):
        payments.create_payment(self.conn, self.staff, self.enr, 1, 3200, now=T0)
        with self.assertRaisesRegex(ValidationError, "一併刪除報名"):
            self.ask()
        rid = self.ask(close_enrollment=False)
        enrollments.decide_refunds(self.conn, self.admin, [rid], True, ADMIN_PW, now=T0)
        self.assertEqual(len(people.list_enrollments(self.conn, self.student)), 1)
        self.assertEqual(payments.student_summary(self.conn, self.student, T0.date())["remaining"], 4)

    def test_batch_is_all_or_nothing(self):
        rid = self.ask()
        with self.assertRaises(ValidationError):
            enrollments.decide_refunds(self.conn, self.admin, [rid, 999], True, ADMIN_PW, now=T0)
        self.assertEqual(self.bal().remaining, 4)

    def test_monthly_report(self):
        jan = datetime(2027, 1, 5, 11, 0)
        leave_id = self.ask(amount=3000)
        enrollments.decide_refunds(self.conn, self.admin, [leave_id], True, ADMIN_PW, now=jan)
        dec = data.store_overview(self.conn, 2026, 12, jan)
        o = data.store_overview(self.conn, 2027, 1, jan)
        self.assertEqual((dec["received"]["amount"], dec["refunded"]["amount"]), (3200, 0))       # 原本收款月份不變
        self.assertEqual((o["received"]["amount"], o["refunded"]["amount"]), (0, 3000))
        self.assertEqual(o["prepaid"]["value"], 0)
        html = render.monthly_html(data.monthly_report(self.conn, 2027, 1, now=jan))
        self.assertIn("退款申請：1 筆", html)
        self.assertIn("核准退款", html)


class TestTeacherFilter(Base):
    def test_filter(self):
        other = people.create_teacher(self.conn, self.staff, "林老師", [self.piano1], now=T0)
        s2 = people.create_student(self.conn, self.staff, "李小華", "2012-05-01", now=T0)
        e2 = people.create_enrollment(self.conn, self.staff, s2, self.piano1, other, now=T0)
        find = lambda t, **k: [r["id"] for r in people.search_students(self.conn, teacher_id=t, **k)]
        self.assertEqual(find(self.teacher), [self.student])
        self.assertEqual(find(other), [s2])
        self.assertEqual(find(other, keyword="王"), [])
        self.assertEqual(people.teacher_student_counts(self.conn), {self.teacher: 1, other: 1})
        enrollments.delete_enrollment(self.conn, self.staff, e2, now=T0)
        self.assertEqual(find(other), [])


class TestMigration(unittest.TestCase):
    def test_v8_to_v9(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "old.db"
            c = db.connect(path)
            c.execute("DROP TABLE refund_requests")
            c.execute("ALTER TABLE payments DROP COLUMN refunded_at")
            c.execute("UPDATE schema_version SET version = 8")
            c.close()
            c = db.connect(path)
            try:
                self.assertEqual(c.execute("SELECT version FROM schema_version").fetchone()[0], db.SCHEMA_VERSION)
                self.assertIn("refunded_at", {r["name"] for r in c.execute("PRAGMA table_info(payments)")})
                self.assertEqual(c.execute("SELECT COUNT(*) FROM refund_requests").fetchone()[0], 0)
            finally:
                c.close()


class TestReleaseNotes(Base):
    def test_current_version_has_publishable_notes(self):          # 忘了寫、或寫了不能公開的內容，建置就會失敗
        self.assertEqual(check_notes.check(release_notes.NOTES.get(scs.__version__)), [])
        for v, items in release_notes.NOTES.items():
            self.assertEqual(check_notes.check(items), [], v)

    def test_blocked_words(self):
        for bad in ("修正授權檢查的漏洞", "資料庫升級到第 9 版", "改用 scrypt 保護", "修正 people.py", "refunded_at 新增",
                    "稽核紀錄更完整", "從 https://example.com 下載", "通過 200 個測試", "密碼重設更安全"):
            self.assertTrue(check_notes.check([bad]), bad)
        for good in ("提升系統安全性", "提升系統穩定性", "學生頁面開啟更快", "爵士鼓課請先勾選「鼓組」", "新增 DAW 課程"):
            self.assertEqual(check_notes.check([good]), [], good)
        self.assertTrue(check_notes.check([]))
        self.assertTrue(check_notes.check(["字" * 46]))
        self.assertTrue(check_notes.check(["好"] * 7))
        with self.assertRaises(SystemExit):
            check_notes.approved_text("0.0.1")

    def test_shown_once_and_skipped_versions(self):
        notes = {"1.2.0": ("c",), "1.1.10": ("b",), "1.1.9": ("a",)}
        with mock.patch.object(release_notes, "NOTES", notes):
            self.assertEqual([v for v, _ in release_notes.unseen(self.conn, "1.1.10")], ["1.1.10"])   # 沒有紀錄：只列這版
            release_notes.mark_seen(self.conn, "1.1.8")
            self.assertEqual([v for v, _ in release_notes.unseen(self.conn, "1.1.10")], ["1.1.10", "1.1.9"])
            release_notes.mark_seen(self.conn, "1.1.10")
            self.assertEqual(release_notes.unseen(self.conn, "1.1.10"), [])


@unittest.skipUnless(os.environ.get("QT_QPA_PLATFORM") == "offscreen", "需要 offscreen Qt")
class TestUi118(Base):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def page(self):
        from ui.people_pages import StudentsPage
        p = StudentsPage(self.conn, lambda: self.staff)
        p.table.selectRow(0)
        return p

    def actions(self, page, row):
        return [a.text() for a in page.row_menu(row).actions()]

    def test_row_menu(self):
        people.create_enrollment(self.conn, self.staff, self.student, self.piano1, self.teacher, now=T0)
        p = self.page()
        paid = p.pay_ids.index(self.pay)
        self.assertTrue(any("申請退款" in t for t in self.actions(p, paid)))
        self.assertTrue(any("刪除這個報名" in t for t in self.actions(p, 1 - paid)))
        with mock.patch("ui.alerts.confirm", return_value=True), mock.patch("ui.alerts.info"):
            p.delete_enrollment(p.row_enrollments[1 - paid])
        self.assertEqual(len(p.row_enrollments), 1)
        enrollments.request_refund(self.conn, self.staff, self.pay, "學生不再上課", amount=100)
        p.refresh()
        self.assertEqual(p.pay_table.item(0, 5).text(), "退款中")
        self.assertTrue(any("等待最高管理員" in t for t in self.actions(p, 0)))

    def test_teacher_filter_and_button_rows(self):
        from PySide6.QtWidgets import QPushButton
        p = self.page()
        p.resize(1100, 700)
        p.show()
        self.app.processEvents()
        y = {b.text(): b.mapTo(p, b.rect().topLeft()).y() for b in p.detail.findChildren(QPushButton)}
        for first in ("繳費", "編輯資料", "報名課程"):
            for second in ("延長", "移植", "設為休", "刪除學生"):
                self.assertLess(y[first], y[second])
        p.teacher_filter.setCurrentIndex(p.teacher_filter.findData(self.teacher))
        self.assertEqual([r["id"] for r in p.rows], [self.student])
        p.refresh()
        self.assertEqual(p.teacher_filter.currentData(), self.teacher)          # 重新整理後保留選擇
        p.close()

    def test_refund_dialog_requires_reason(self):
        from ui.refund_dialog import RefundDialog
        d = RefundDialog(self.conn, self.pay, "王小明")
        self.assertFalse(d.ok.isEnabled())
        d.category.setCurrentIndex(d.category.findData("其他"))
        self.assertFalse(d.ok.isEnabled())
        d.detail.setText("家長要求")
        self.assertTrue(d.ok.isEnabled())

    def test_dashboard_approval(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QPushButton
        from ui.dashboard import Dashboard
        enrollments.request_refund(self.conn, self.staff, self.pay, "學生不再上課", amount=100)
        dash = Dashboard(self.conn, lambda: self.staff)
        self.assertFalse(any("核准勾選" in b.text() for b in dash.findChildren(QPushButton)))
        dash = Dashboard(self.conn, lambda: self.admin)
        dash.resize(1100, 700)
        dash.show()
        self.app.processEvents()
        t = dash.refund_table
        for col in (0, 1):                                    # 點勾選框或點那一列，都只切換一次
            before = t.item(0, 0).checkState()
            r = t.visualItemRect(t.item(0, col))
            pos = r.center()
            if col == 0:
                from PySide6.QtWidgets import QStyle, QStyleOptionViewItem
                o = QStyleOptionViewItem()
                o.rect = r
                o.features = QStyleOptionViewItem.HasCheckIndicator
                pos = t.style().subElementRect(QStyle.SE_ItemViewItemCheckIndicator, o, t).center()
            QTest.mouseClick(t.viewport(), Qt.LeftButton, Qt.NoModifier, pos)
            self.assertNotEqual(t.item(0, 0).checkState(), before, col)
        t.item(0, 0).setCheckState(Qt.Checked)
        with mock.patch("ui.alerts.confirm_critical", return_value=ADMIN_PW), mock.patch("ui.alerts.info"):
            dash.decide_refunds(True)
        self.assertIsNone(dash.refund_table)
        dash.close()

    def test_whats_new_shown_once(self):
        from ui import whats_new
        with mock.patch.object(whats_new.WhatsNewDialog, "exec") as ex:
            whats_new.show_if_updated(self.conn)
            whats_new.show_if_updated(self.conn)
        self.assertEqual(ex.call_count, 1)


if __name__ == "__main__":
    unittest.main()
