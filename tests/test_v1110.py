"""v1.1.10：不能排課的原因寫清楚、過期可直接申請延長、設備不綁定排課、自己改名稱與密碼、交接內容可修改。"""
import os
import unittest
from datetime import date
from unittest import mock

from scs import audit, auth, release_notes, updater
from scs.errors import AuthError, ConflictError, PermissionDenied, ValidationError
from scs.services import attendance, handover, leave, lessons, payments, people, report_lock
from tests.helpers import ADMIN_PW, STAFF_PW, T0, Base

D = "2026-12-03"
NEW_PW = "brand-new-pass-1"
OFFSCREEN = os.environ.get("QT_QPA_PLATFORM") == "offscreen"


class TestReasons(Base):
    def book(self, d, t="14:30", enr=None, **kw):
        return lessons.schedule_lesson(self.conn, self.staff, enr or self.enr, d, t, self.room_a, now=T0, **kw)

    def why(self, d, **kw):
        with self.assertRaises(ConflictError) as cm:
            self.book(d, **kw)
        return cm.exception.reasons

    def four(self):
        return [self.book(d) for d in ("2026-12-02", "2026-12-09", "2026-12-16", "2026-12-23")]

    def test_not_paid(self):
        e = people.create_enrollment(self.conn, self.staff, self.student, self.piano1, self.teacher, now=T0)
        self.assertEqual(self.why(D, enr=e), ["王小明 的這門課還沒有繳費紀錄，請先到「學生」頁登記繳費"])

    def test_full_lists_where_the_lessons_are(self):
        self.four()
        r = self.why("2026-12-10")
        self.assertEqual(len(r), 1)
        self.assertIn("堂數已排滿", r[0])
        self.assertIn("12/09 14:30", r[0])
        self.assertIn("調整時間／教室", r[0])

    def test_past_expiry(self):
        r = self.why("2027-01-02")
        self.assertEqual(len(r), 1)
        self.assertIn("到期日是 2026-12-31", r[0])
        self.assertIn("還有 4 堂沒排", r[0])
        self.assertIn("晚了 2 天", r[0])
        self.assertEqual(payments.why_no_credit(self.conn, self.enr, "2027-01-02")[1], self.pay)

    def test_full_and_past_expiry_does_not_suggest_moving(self):
        self.four()
        r, extend = payments.why_no_credit(self.conn, self.enr, "2027-01-02")
        self.assertIn("也已經超過", r[0])
        self.assertNotIn("調整時間", r[0])
        self.assertIsNone(extend)                       # 沒有多的堂數，延長也排不了

    def test_before_paid_day_and_used_up(self):
        self.assertIn("2026-12-01 繳的", self.why("2026-11-30")[0])
        for lid, d in zip(self.four(), (2, 9, 16, 23)):
            when = T0.replace(day=d, hour=15, minute=0)
            for party in ("student", "teacher"):
                attendance.check_in(self.conn, self.staff, lid, party, now=when)
        r, _ = payments.why_no_credit(self.conn, self.enr, "2026-12-30")
        self.assertIn("堂數已用完", r[0])
        self.assertIn("已上 4 堂", r[0])

    def test_makeup_after_booking_normally(self):
        """請假後用「新增課堂」補了課，再按「安排調課」：說清楚堂數排到哪裡去了。"""
        ids = self.four()
        leave.request_leave(self.conn, self.staff, ids[1], "student", "事假", "LINE", "有事", now=T0)
        self.book("2026-12-11")
        r = self.why("2026-12-12", makeup_of=ids[1], reason="補課")
        self.assertIn("12/11 14:30", r[0])

    def test_weekly_batch_reason(self):
        with self.assertRaises(ConflictError) as cm:
            lessons.schedule_weekly(self.conn, self.staff, self.enr, "2026-12-02", "14:30", self.room_a, 5, now=T0)
        self.assertEqual(len(cm.exception.reasons), 1)
        self.assertIn("這次要排的", cm.exception.reasons[0])
        self.assertNotIn("12/02", cm.exception.reasons[0])       # 沒有存檔的課不能說成已經排了
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM lessons").fetchone()[0], 0)

    def test_conflict_names_the_other_lesson(self):
        self.book(D)
        s2 = people.create_student(self.conn, self.staff, "李小華", "2012-05-01", now=T0)
        e2 = people.create_enrollment(self.conn, self.staff, s2, self.guitar1, self.teacher, now=T0)
        payments.create_payment(self.conn, self.staff, e2, 1, now=T0)
        r = self.why(D, enr=e2)
        self.assertTrue(r[0].startswith("陳老師 在 2026-12-03 14:30 已有其他課：王小明（"), r)
        self.assertTrue(r[1].startswith("教室 A 教室 在 2026-12-03 14:30 已被使用：王小明（"), r)

    def test_move_past_expiry(self):
        lid = self.book(D)
        with self.assertRaisesRegex(ConflictError, "到期日是 2026-12-31，2027-01-05 晚了 5 天"):
            lessons.reschedule_lesson(self.conn, self.staff, lid, "2027-01-05", now=T0, reason="x")


class TestOwnAccount(Base):
    def test_rename(self):
        s = auth.change_own_name(self.conn, self.staff, "  小　艾 ", now=T0)
        self.assertEqual((s.display_name, s.user_id, s.role), ("小 艾", self.staff.user_id, "staff"))
        self.assertEqual(auth.login(self.conn, "amy", STAFF_PW, now=T0).display_name, "小 艾")
        texts = [r["summary"] for r in audit.monthly_summary(self.conn, 2026, 12)]
        self.assertIn("修改顯示名稱：Amy → 小 艾", texts)
        for bad, msg in (("", "空白"), ("　", "空白"), ("小 艾", "沒有改變"), ("老闆", "已經有其他帳號"),
                         ("x" * 21, "最多")):
            with self.assertRaisesRegex(ValidationError, msg):
                auth.change_own_name(self.conn, s, bad, now=T0)

    def test_own_password(self):
        with self.assertRaises(AuthError):
            auth.change_password(self.conn, self.staff, "wrong-password", NEW_PW, now=T0)
        for bad in (STAFF_PW, "short"):
            with self.assertRaises(ValidationError):
                auth.change_password(self.conn, self.staff, STAFF_PW, bad, now=T0)
        auth.change_password(self.conn, self.staff, STAFF_PW, NEW_PW, now=T0)
        self.assertEqual(auth.login(self.conn, "amy", NEW_PW, now=T0).user_id, self.staff.user_id)
        with self.assertRaises(AuthError):
            auth.login(self.conn, "amy", STAFF_PW, now=T0)
        self.assertFalse(any(NEW_PW in str(tuple(r)) for r in self.conn.execute("SELECT * FROM audit_logs")))

    def test_root_password_changes_report_password(self):
        before = report_lock.keys(self.conn)
        auth.change_password(self.conn, self.admin, ADMIN_PW, NEW_PW, now=T0)
        self.assertNotEqual(report_lock.keys(self.conn), before)


class TestHandoverEdit(Base):
    def setUp(self):
        super().setUp()
        auth.create_staff(self.conn, self.admin, "bob", "Bob", STAFF_PW, now=T0)
        self.bob = auth.login(self.conn, "bob", STAFF_PW, now=T0)
        self.nid = handover.add_note(self.conn, self.staff, "打電話給家長", now=T0)

    def text(self):
        return self.conn.execute("SELECT content FROM handover_notes WHERE id = ?", (self.nid,)).fetchone()[0]

    def test_edit_rules(self):
        handover.update_note(self.conn, self.staff, self.nid, content="下午打電話給家長", now=T0)
        handover.update_note(self.conn, self.admin, self.nid, content="明天打電話給家長", now=T0)
        with self.assertRaises(PermissionDenied):
            handover.update_note(self.conn, self.bob, self.nid, content="亂改", now=T0)
        handover.update_note(self.conn, self.bob, self.nid, category="service", now=T0)     # 分類照舊任何人都能改
        with self.assertRaises(ValidationError):
            handover.update_note(self.conn, self.staff, self.nid, content=" ", now=T0)
        self.assertEqual(self.text(), "明天打電話給家長")
        handover.set_done(self.conn, self.bob, self.nid, now=T0)
        with self.assertRaisesRegex(ValidationError, "已經完成"):
            handover.update_note(self.conn, self.staff, self.nid, content="x", now=T0)


class TestVersionOrder(Base):
    def test_two_digit_version_is_newer(self):
        self.assertGreater(updater.parse_version("1.1.10"), updater.parse_version("1.1.9"))
        with mock.patch.object(release_notes, "NOTES", {"1.1.10": ("新",), "1.1.9": ("舊",)}):
            release_notes.mark_seen(self.conn, "1.1.9")
            self.assertEqual([v for v, _ in release_notes.unseen(self.conn, "1.1.10")], ["1.1.10"])


@unittest.skipUnless(OFFSCREEN, "需要 offscreen Qt")
class TestUi1110(Base):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def dialog(self, d, **kw):
        from ui.schedule_dialog import ScheduleDialog
        return ScheduleDialog(self.conn, self.staff, day=date.fromisoformat(d), slot="14:30", **kw)

    def test_reasons_shown_before_saving_and_extend(self):
        dlg = self.dialog("2027-01-02")
        self.assertIn("到期日是 2026-12-31", dlg.info.text())
        with mock.patch("scs.clock.now", return_value=T0):
            dlg.refresh()
            self.assertFalse(dlg.extend_btn.isHidden())
            with mock.patch("ui.extension_dialog.ExtensionDialog.exec", return_value=1), mock.patch("ui.alerts.info"):
                dlg.extend_btn.click()
            self.assertTrue(dlg.extend_btn.isHidden())
            self.assertIn("等待核准", dlg.info.text())
            dlg.date.setDate(dlg.date.date().addDays(-10))
        self.assertIn("此筆繳費", dlg.info.text())
        self.assertEqual(len(leave.pending_extensions(self.conn)), 1)

    def test_teacher_conflict_shown_before_saving(self):
        lessons.schedule_lesson(self.conn, self.staff, self.enr, D, "14:30", self.room_a, now=T0)
        dlg = self.dialog(D)
        self.assertIn("陳老師 在 2026-12-03 14:30 已有其他課", dlg.info.text())

    def test_edit_keeps_original_room(self):
        lid = lessons.schedule_lesson(self.conn, self.staff, self.enr, D, "14:30", self.room_p, now=T0)
        les = next(r for r in lessons.lessons_between(self.conn, D, D) if r["id"] == lid)
        dlg = self.dialog("2026-12-04", mode="edit", lesson=les)
        self.assertEqual(dlg.room.currentData(), self.room_p)

    def test_account_dialog(self):
        from ui.account_dialog import AccountDialog
        d = AccountDialog(self.conn, self.staff)
        with mock.patch("ui.alerts.info"), mock.patch("ui.alerts.error") as err:
            d.name.setText("小艾")
            d.save_name_btn.click()
            self.assertEqual(d.session.display_name, "小艾")
            d.old.setText(STAFF_PW)
            d.new.setText(NEW_PW)
            d.again.setText("different-1")
            d.save_pw_btn.click()
            self.assertEqual(err.call_count, 1)
            d.again.setText(NEW_PW)
            d.save_pw_btn.click()
        self.assertEqual(auth.login(self.conn, "amy", NEW_PW).user_id, self.staff.user_id)
        self.assertEqual(d.new.text(), "")

    def test_main_window_uses_new_name(self):
        from ui.main_window import ActivityFilter, MainWindow
        w = MainWindow(self.conn, self.staff, ActivityFilter())
        try:
            def fake(dlg):
                dlg.session = auth.change_own_name(self.conn, dlg.session, "小艾")
            with mock.patch("ui.account_dialog.AccountDialog.exec", fake):
                w.edit_account()
            self.assertEqual(w.session.display_name, "小艾")
            self.assertIn("小艾", w.who.text())
        finally:
            w.timer.stop()
            w.close()

    def test_handover_edit_button(self):
        from PySide6.QtWidgets import QPushButton
        from ui.handover_page import EditDialog, HandoverPage
        handover.add_note(self.conn, self.staff, "舊文字", now=T0)
        page = HandoverPage(self.conn, lambda: self.staff)
        b = next(x for x in page.findChildren(QPushButton) if x.text() == "修改")

        def fake(dlg):
            self.assertEqual(dlg.editor.toPlainText(), "舊文字")
            dlg.editor.setPlainText("新文字")
            return EditDialog.Accepted
        with mock.patch.object(EditDialog, "exec", fake), mock.patch("ui.alerts.info"):
            b.click()
        self.assertEqual(page.shown[0]["content"], "新文字")


if __name__ == "__main__":
    unittest.main()
