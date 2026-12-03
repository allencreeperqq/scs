"""v0.7：報表 PDF 加密（管理員層級密碼）、課程異動必填原因、拖曳調課、全店總覽與金額異常。"""
import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime

from scs import audit, auth, db, pdfcrypt
from scs.errors import AuthError, PermissionDenied, ValidationError
from scs.reports import data, render
from scs.services import lessons, payments, people, report_lock, review
from tests.helpers import ADMIN_PW, STAFF_PW, T0, Base

try:
    from PySide6.QtWidgets import QApplication
except ImportError:  # pragma: no cover
    QApplication = None

MANAGER_PW = "manager-pass-1"


def _qt():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def _set_pw_direct(conn, pw):
    import json
    db.set_setting(conn, report_lock.KEY, json.dumps([{"at": "2026-12-01 10:00:00", "by": "測試",
                                                       "pw": report_lock._obf(pw)}]))


class TestReportPassword(Base):
    def setUp(self):
        super().setUp()
        auth.create_user(self.conn, self.admin, "mgr", "王經理", MANAGER_PW, role="manager", now=T0)
        self.mgr = auth.login(self.conn, "mgr", MANAGER_PW, now=T0)

    def test_only_manager_or_root_can_set_and_needs_login_password(self):
        with self.assertRaises(PermissionDenied):
            report_lock.set_password(self.conn, self.staff, "report-123", STAFF_PW, now=T0)
        with self.assertRaises(AuthError):
            report_lock.set_password(self.conn, self.mgr, "report-123", "wrong", now=T0)
        with self.assertRaises(ValidationError):
            report_lock.set_password(self.conn, self.mgr, "abc", MANAGER_PW, now=T0)
        self.assertFalse(report_lock.is_set(self.conn))
        report_lock.set_password(self.conn, self.mgr, "report-123", MANAGER_PW, now=T0)
        self.assertEqual(report_lock.current(self.conn), "report-123")
        self.assertEqual(report_lock.info(self.conn)["set_by"], "王經理")
        report_lock.set_password(self.conn, self.admin, "report-456", ADMIN_PW, now=T0)
        self.assertEqual(report_lock.current(self.conn), "report-456")
        with self.assertRaises(ValidationError):
            report_lock.set_password(self.conn, self.admin, "report-456", ADMIN_PW, now=T0)    # 和目前相同
        # 歷次密碼都找得到（舊報表要用舊密碼開）
        rows = report_lock.reveal(self.conn, self.mgr, MANAGER_PW, now=T0)
        self.assertEqual([r[2] for r in rows], ["report-456", "report-123"])
        with self.assertRaises(PermissionDenied):
            report_lock.reveal(self.conn, self.staff, STAFF_PW, now=T0)
        # 密碼不會出現在資料庫明文、稽核紀錄
        dump = "\n".join(self.conn.iterdump())
        self.assertNotIn("report-123", dump)
        self.assertNotIn("report-456", dump)
        self.assertIn("設定報表 PDF 密碼", [e["summary"] for e in audit.monthly_summary(self.conn, 2026, 12)])


@unittest.skipIf(QApplication is None, "未安裝 PySide6")
class TestPdfEncryption(Base):
    @classmethod
    def setUpClass(cls):
        cls.app = _qt()

    def _report_pdf(self, path, password):
        from ui.pdf import html_to_pdf
        rep = data.monthly_report(self.conn, 2026, 12, generated_by="測試", now=T0)
        html_to_pdf(render.monthly_html(rep), path, landscape=True, password=password)

    def test_encrypted_pdf_needs_password(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "r.pdf")
            self._report_pdf(path, "report-123")
            raw = open(path, "rb").read()
            self.assertTrue(raw.startswith(b"%PDF-1.7"))
            self.assertTrue(pdfcrypt.is_encrypted(raw))
            self.assertTrue(pdfcrypt.check_password(raw, "report-123"))
            self.assertFalse(pdfcrypt.check_password(raw, "report-124"))
            self.assertNotIn("上課月報表".encode("utf-16-be"), raw)
            # 用 Qt 內建的 PDF 閱讀器（Chromium 的 PDFium）實際打開
            try:
                from PySide6.QtPdf import QPdfDocument
            except ImportError:      # pragma: no cover
                QPdfDocument = None
            if QPdfDocument is not None:
                doc = QPdfDocument()
                doc.load(path)
                self.assertEqual(doc.error(), QPdfDocument.Error.IncorrectPassword)
                doc2 = QPdfDocument()
                doc2.setPassword("report-123")
                doc2.load(path)
                self.assertEqual(doc2.error(), QPdfDocument.Error.None_)
                self.assertGreaterEqual(doc2.pageCount(), 1)
                self.assertIn("報表", doc2.getAllText(0).text())
            # 有 poppler 時再用第二套閱讀器確認
            if os.name != "nt" and shutil.which("pdftotext"):
                ok = subprocess.run(["pdftotext", "-upw", "report-123", path, "-"], capture_output=True)
                self.assertEqual(ok.returncode, 0)
                self.assertIn("報表", ok.stdout.decode())
                bad = subprocess.run(["pdftotext", "-upw", "nope", path, "-"], capture_output=True)
                self.assertNotEqual(bad.returncode, 0)

    def test_cannot_encrypt_twice_or_garbage(self):
        with self.assertRaises(ValueError):
            pdfcrypt.encrypt_pdf(b"hello", "abcdef")
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "r.pdf")
            self._report_pdf(path, "report-123")
            with self.assertRaises(ValueError):
                pdfcrypt.encrypt_pdf(open(path, "rb").read(), "abcdef")

    def test_history_waits_for_password_then_encrypts(self):
        from ui import history
        with tempfile.TemporaryDirectory() as d:
            conn = db.connect(os.path.join(d, "scs.db"))
            self.assertEqual(history.export_due(conn, datetime(2027, 1, 2, 9, 0)), [])   # 沒密碼：先不匯出
            self.assertIsNone(db.get_setting(conn, "history_last_month"))
            _set_pw_direct(conn, "hist-pass-1")
            paths = history.export_due(conn, datetime(2027, 1, 2, 9, 0))
            self.assertEqual([p.name for p in paths], ["2026年12月_總表.pdf"])
            raw = paths[0].read_bytes()
            self.assertTrue(pdfcrypt.is_encrypted(raw))
            self.assertTrue(pdfcrypt.check_password(raw, "hist-pass-1"))
            conn.close()


class TestChangeReasons(Base):
    def test_reschedule_requires_reason_and_is_reported(self):
        lid = lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-03", "14:30", self.room_a, now=T0)
        with self.assertRaises(ValidationError):
            lessons.reschedule_lesson(self.conn, self.staff, lid, start_time="15:30", now=T0)
        with self.assertRaises(ValidationError):
            lessons.reschedule_lesson(self.conn, self.staff, lid, start_time="15:30", now=T0, reason="  ")
        with self.assertRaises(ValidationError):           # 沒有任何改變
            lessons.reschedule_lesson(self.conn, self.staff, lid, start_time="14:30", now=T0, reason="x")
        lessons.reschedule_lesson(self.conn, self.staff, lid, start_time="15:30", now=T0, reason="學生學校活動")
        note = self.conn.execute("SELECT status_note FROM lessons WHERE id = ?", (lid,)).fetchone()[0]
        self.assertIn("學生學校活動", note)
        self.assertIn("14:30", note)
        summ = [e["summary"] for e in audit.monthly_summary(self.conn, 2026, 12)]
        self.assertTrue(any("調課" in x and "學生學校活動" in x and "王小明" in x for x in summ))
        rep = data.monthly_report(self.conn, 2026, 12, now=T0)
        self.assertIn("學生學校活動", render.monthly_html(rep))

    def test_cancel_absent_makeup_record_reason(self):
        a = lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-03", "14:30", self.room_a, now=T0)
        lessons.cancel_lesson(self.conn, self.staff, a, "颱風停課", now=T0)
        self.assertTrue(any("颱風停課" in e["summary"] for e in audit.monthly_summary(self.conn, 2026, 12)))
        b = lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-01", "10:30", self.room_a, now=T0)
        review.mark_absent(self.conn, self.staff, b, now=datetime(2026, 12, 1, 12, 0), reason="打電話沒接")
        note = self.conn.execute("SELECT status_note FROM lessons WHERE id = ?", (b,)).fetchone()[0]
        self.assertIn("打電話沒接", note)
        from scs.services import leave
        t1 = datetime(2026, 12, 1, 12, 5)
        c = lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-04", "14:30", self.room_a, now=t1)
        leave.request_leave(self.conn, self.staff, c, "student", "病假", "LINE", "感冒", now=t1)
        m = lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-05", "14:30", self.room_a,
                                    makeup_of=c, now=t1, reason="感冒好了補課")
        self.assertIn("感冒好了補課", self.conn.execute("SELECT status_note FROM lessons WHERE id = ?",
                                                     (m,)).fetchone()[0])
        self.assertTrue(any("安排調課" in e["summary"] and "感冒好了補課" in e["summary"]
                            for e in audit.monthly_summary(self.conn, 2026, 12)))


@unittest.skipIf(QApplication is None, "未安裝 PySide6")
class TestDragReschedule(Base):
    @classmethod
    def setUpClass(cls):
        cls.app = _qt()

    def setUp(self):
        super().setUp()
        from ui import alerts, notify_dialog
        self._orig = (alerts.ask_reason, notify_dialog.NotifyDialog.exec, alerts.error, alerts.info)
        self.asked, self.errors = [], []
        alerts.error = lambda parent, message, title="": self.errors.append(str(message))
        alerts.info = lambda parent, text: None

        def fake_reason(parent, title, message, detail=None, **kw):
            self.asked.append((title, message, detail))
            return self.reply
        alerts.ask_reason = fake_reason
        notify_dialog.NotifyDialog.exec = lambda self_: 0
        self.reply = "家長要求改時間"

    def tearDown(self):
        from ui import alerts, notify_dialog
        alerts.ask_reason, notify_dialog.NotifyDialog.exec, alerts.error, alerts.info = self._orig
        super().tearDown()

    def page(self, mode, anchor):
        from ui.calendar_page import CalendarPage
        p = CalendarPage(self.conn, lambda: self.staff)
        p.resize(1200, 800)
        p.anchor = anchor
        p.set_mode(mode)
        return p

    def lesson(self, lid):
        return self.conn.execute("SELECT * FROM lessons WHERE id = ?", (lid,)).fetchone()

    def test_drop_in_week_view_moves_lesson_after_reason(self):
        from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt
        from PySide6.QtGui import QDropEvent
        from ui.calendar_page import LESSON_MIME
        lid = lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-03", "14:30", self.room_a, now=T0)
        p = self.page("week", datetime(2026, 12, 3).date())
        sl = lessons.slots(self.conn)
        row, col = sl.index("16:30"), p.week_days().index(datetime(2026, 12, 4).date())
        t = p.table
        pos = QPoint(t.columnViewportPosition(col) + 5, t.rowViewportPosition(row) + 5)
        mime = QMimeData()
        mime.setData(LESSON_MIME, str(lid).encode())
        ev = QDropEvent(QPointF(pos), Qt.MoveAction, mime, Qt.LeftButton, Qt.NoModifier)
        self.assertTrue(p.eventFilter(t.viewport(), ev))
        self.app.processEvents()
        self.assertEqual(self.asked, [])                               # 拖曳還沒結束：不可以跳視窗
        p.finish_drag()
        self.assertEqual(self.lesson(lid)["start_time"], "14:30")      # 還沒填原因前不會動
        for _ in range(5):
            self.app.processEvents()
        les = self.lesson(lid)
        self.assertEqual((les["lesson_date"], les["start_time"]), ("2026-12-04", "16:30"))
        self.assertIn("家長要求改時間", les["status_note"])
        self.assertEqual(self.asked[0][0], "拖曳調課")
        self.assertIn("原本", self.asked[0][2])

    def test_cancel_reason_keeps_lesson(self):
        lid = lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-03", "14:30", self.room_a, now=T0)
        p = self.page("week", datetime(2026, 12, 3).date())
        self.reply = None                       # 使用者按取消
        target = p.drop_target(lid, lessons.slots(self.conn).index("15:30"), 2)
        p.move_lesson(lid, target)
        self.assertEqual(self.lesson(lid)["start_time"], "14:30")

    def test_day_view_targets(self):
        lid = lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-03", "14:30", self.room_a, now=T0)
        band = people.create_room(self.conn, self.admin, "練團室", "amp", now=T0)
        people.set_room_kind(self.conn, self.admin, band, "band", now=T0)
        # 先準備好另一堂課（UI 操作用的是現在時間，之後不能再用較早的時間寫入）
        other = people.create_student(self.conn, self.staff, "李同學", "2012-05-01", "0933111222", now=T0)
        en2 = people.create_enrollment(self.conn, self.staff, other, self.guitar1, self.teacher, now=T0)
        payments.create_payment(self.conn, self.staff, en2, 1, 3200, now=T0)
        t2 = people.create_teacher(self.conn, self.staff, "林老師", [self.guitar1], now=T0)
        x = lessons.schedule_lesson(self.conn, self.staff, en2, "2026-12-03", "15:30", self.room_a, teacher_id=t2,
                                    now=T0)
        p = self.page("day", datetime(2026, 12, 3).date())
        cols = [c[0] for c in p.columns]
        row = lessons.slots(self.conn).index("14:30")
        self.assertIsNone(p.drop_target(lid, row, cols.index(self.room_a)))          # 放回原處：沒變
        self.assertEqual(p.drop_target(lid, row, cols.index(band))["room_id"], band)   # 練團室也可以排課（既有規則）
        # 依教室檢視：拖到別的教室欄 = 換教室
        p.move_lesson(lid, p.drop_target(lid, row, cols.index(self.room_p)))
        self.assertEqual(self.lesson(lid)["room_id"], self.room_p)
        # 那間教室已被占用時，服務層拒絕，課堂不動
        p.refresh()
        p.move_lesson(lid, p.drop_target(lid, row + 1, [c[0] for c in p.columns].index(self.room_a)))
        self.assertEqual(self.lesson(lid)["start_time"], "14:30")
        self.assertEqual(self.lesson(x)["start_time"], "15:30")
        self.assertTrue(any("已被使用" in e or "已有其他課" in e for e in self.errors), self.errors)
        # 月檢視：拖到別天，時段不變
        m = self.page("month", datetime(2026, 12, 3).date())
        cell = next(k for k, d in m.month_cells.items() if d.isoformat() == "2026-12-10")
        m.move_lesson(lid, m.drop_target(lid, *cell))
        les = self.lesson(lid)
        self.assertEqual((les["lesson_date"], les["start_time"]), ("2026-12-10", "14:30"))

    def test_checked_in_lesson_not_draggable(self):
        from scs.services import attendance
        from ui.calendar_page import LessonChip
        lid = lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-01", "10:30", self.room_a, now=T0)
        r = next(x for x in lessons.lessons_between(self.conn, "2026-12-01", "2026-12-01") if x["id"] == lid)
        self.assertTrue(LessonChip(r).draggable)
        attendance.check_in(self.conn, self.staff, lid, "student", now=datetime(2026, 12, 1, 10, 31))
        r = next(x for x in lessons.lessons_between(self.conn, "2026-12-01", "2026-12-01") if x["id"] == lid)
        self.assertFalse(LessonChip(r).draggable)


class TestStoreOverview(Base):
    def test_month_end_expiry_is_forfeited_exactly_once(self):
        """setUp 的繳費 2026-12-31 到期：12 月仍是預收款，1 月才算作廢，2 月不再重複。"""
        got = []
        for y, m in ((2026, 12), (2027, 1), (2027, 2)):
            o = data.store_overview(self.conn, y, m, now=datetime(2027, 3, 5, 9, 0))
            got.append((o["prepaid"]["lessons"], o["forfeited"]["lessons"]))
        self.assertEqual(got, [(4, 0), (0, 4), (0, 0)])

    def _enr(self, name, phone):
        s = people.create_student(self.conn, self.staff, name, "2012-05-01", phone, now=T0)
        return people.create_enrollment(self.conn, self.staff, s, self.guitar1, self.teacher, now=T0)

    def test_totals_and_anomalies(self):
        db.set_setting(self.conn, "review_required_from", "2027-01-01")    # 這個測試不測每日核對
        normal = [self._enr(f"學生{i}", f"09110000{i:02d}") for i in range(6)]
        for e in normal:
            payments.create_payment(self.conn, self.staff, e, 1, 3200, now=T0)
        zero = self._enr("零元", "0922000001")
        odd = self._enr("怪金額", "0922000002")
        late = self._enr("補登", "0922000003")
        payments.create_payment(self.conn, self.staff, zero, 1, 0, now=T0)
        payments.create_payment(self.conn, self.staff, odd, 1, 1999, now=T0)
        payments.create_payment(self.conn, self.staff, late, 1, 3200, paid_on="2026-11-20",
                                backdate_reason="上個月忘記登記", now=T0)
        # 一堂完成的課
        lid = lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-01", "10:30", self.room_a, now=T0)
        from scs.services import attendance
        for party in ("student", "teacher"):
            attendance.check_in(self.conn, self.staff, lid, party, now=datetime(2026, 12, 1, 10, 31))
        payments.create_payment(self.conn, self.staff, normal[0], 1, 3200, now=datetime(2026, 12, 2, 23, 30))
        now = datetime(2026, 12, 3, 9, 0)
        o = data.store_overview(self.conn, 2026, 12, now=now)
        self.assertEqual(o["lessons"]["completed"], 1)
        self.assertEqual(o["consumed_value"], 800)                     # 3200 ÷ 4 堂
        self.assertEqual(o["received"]["count"], 10)                   # 11 筆裡有 1 筆繳費日在 11 月
        self.assertEqual(o["received"]["amount"], 3200 * 8 + 1999)
        why = {a["student"]: " ".join(a["reasons"]) for a in o["anomalies"]}
        self.assertIn("金額為 0", why["零元"])
        self.assertIn("尾數", why["怪金額"])
        self.assertIn("低", why["怪金額"])
        self.assertIn("補登", why["補登"])
        self.assertIn("非營業時間", why["學生0"])
        self.assertIn("重複繳費", why["學生0"])
        self.assertNotIn("學生3", why)
        html = render.monthly_html(data.monthly_report(self.conn, 2026, 12, now=now), sections={"overview"})
        self.assertIn("全店總覽與查帳", html)
        self.assertIn("NT$800", html)
        self.assertIn("怪金額", html)
        # 依老師／學生篩選時不印全店資料
        rep = data.monthly_report(self.conn, 2026, 12, teacher_id=self.teacher, now=now)
        self.assertIsNone(rep["overview"])
        self.assertNotIn("全店總覽與查帳", render.monthly_html(rep, "（陳老師）"))


if __name__ == "__main__":
    unittest.main()
