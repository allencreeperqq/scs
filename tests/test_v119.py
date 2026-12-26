"""v1.1.9：日曆（老師填色、上完課灰罩、請假紅叉、今天藍線、目前時間紅線）、管理員重設職員密碼、各項加速。"""
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

from scs import audit, auth, backup, db
from scs.errors import AuthError, PermissionDenied, ValidationError
from scs.reports import data, render
from scs.services import attendance, enrollments, leave, lessons, payments, people, report_lock
from tests.helpers import ADMIN_PW, STAFF_PW, T0, Base

MANAGER_PW = "manager-pass-1"
NEW_PW = "brand-new-pass-1"
D = "2026-12-03"                       # 週四
OFFSCREEN = os.environ.get("QT_QPA_PLATFORM") == "offscreen"


class Base119(Base):
    def setUp(self):
        super().setUp()
        auth.create_user(self.conn, self.admin, "mia", "Mia", MANAGER_PW, "manager", now=T0)
        self.manager = auth.login(self.conn, "mia", MANAGER_PW, now=T0)


class TestStaffPasswordReset(Base119):
    def reset(self, who, target, own, new=NEW_PW):
        auth.reset_staff_password(self.conn, who, target.user_id, new, own, now=T0)

    def test_manager_and_root_can_reset_staff(self):
        for who, own, new in ((self.manager, MANAGER_PW, NEW_PW), (self.admin, ADMIN_PW, NEW_PW + "x")):
            self.reset(who, self.staff, own, new)
            self.assertEqual(auth.login(self.conn, "amy", new, now=T0).user_id, self.staff.user_id)
        with self.assertRaises(AuthError):
            auth.login(self.conn, "amy", STAFF_PW, now=T0)
        texts = [r["summary"] for r in audit.monthly_summary(self.conn, 2026, 12)]
        self.assertEqual(texts.count("重設職員密碼：Amy"), 2)
        self.assertFalse(any(NEW_PW in str(tuple(r)) for r in self.conn.execute("SELECT * FROM audit_logs")))

    def test_reset_unlocks_account(self):
        for _ in range(10):
            with self.assertRaises(AuthError):
                auth.login(self.conn, "amy", "wrong", now=T0)
        self.reset(self.manager, self.staff, MANAGER_PW)
        auth.login(self.conn, "amy", NEW_PW, now=T0)

    def test_limits(self):
        with self.assertRaises(PermissionDenied):
            self.reset(self.staff, self.staff, STAFF_PW)               # 職員不行
        for target in (self.admin, self.manager):                      # 不能改管理員以上（包含自己）
            with self.assertRaises(PermissionDenied):
                self.reset(self.manager, target, MANAGER_PW)
        with self.assertRaises(AuthError):
            self.reset(self.manager, self.staff, "wrong-pass")
        with self.assertRaises(ValidationError):
            self.reset(self.manager, self.staff, MANAGER_PW, "short")
        auth.login(self.conn, "amy", STAFF_PW, now=T0)                 # 都沒有改到


class TestQueries(Base119):
    def test_list_balances_matches_summaries(self):
        others = []
        for i in range(6):
            s = people.create_student(self.conn, self.staff, f"學生{i}", "2012-05-01", now=T0)
            e = people.create_enrollment(self.conn, self.staff, s, self.guitar1, self.teacher, now=T0)
            others.append((s, e, payments.create_payment(self.conn, self.staff, e, i % 3 + 1, 3000, now=T0)))
        payments.void_payment(self.conn, self.admin, others[0][2], "打錯", ADMIN_PW, now=T0)
        r = enrollments.request_refund(self.conn, self.staff, others[1][2], "學生不再上課", amount=100, now=T0)
        enrollments.decide_refunds(self.conn, self.admin, [r], True, ADMIN_PW, now=T0)
        x = leave.request_extension(self.conn, self.staff, others[2][2], "家庭因素", now=T0, days=7)
        leave.decide_extension(self.conn, self.admin, x, True, ADMIN_PW, now=T0)
        done = lessons.schedule_lesson(self.conn, self.staff, self.enr, D, "14:30", self.room_a, now=T0)
        gone = lessons.schedule_lesson(self.conn, self.staff, self.enr, D, "15:30", self.room_a, now=T0)
        self.conn.execute("UPDATE lessons SET status = 'completed' WHERE id = ?", (done,))
        self.conn.execute("UPDATE lessons SET status = 'absent' WHERE id = ?", (gone,))
        for day in (0, 29, 30, 31, 36, 37, 38, 100):
            today = date(2026, 12, 1) + timedelta(days=day)
            fast = payments.list_balances(self.conn, today)
            for sid, s in payments.student_summaries(self.conn, today).items():
                left, until = fast.get(sid, (0, None))
                self.assertEqual((left, until), (s["remaining"], s["next_expiry"] and s["next_expiry"].isoformat()))

    def test_monthly_summary_range(self):
        for ts in ("2026-11-30", "2026-12-01", "2026-12-31", "2027-01-01"):
            audit.log(self.conn, None, "x", summary=ts, now=datetime.fromisoformat(ts + " 23:59:59"))
        got = [r["summary"] for r in audit.monthly_summary(self.conn, 2026, 12)]
        self.assertIn("2026-12-01", got)
        self.assertIn("2026-12-31", got)                                # 12 月要跨年
        self.assertNotIn("2026-11-30", got)
        self.assertNotIn("2027-01-01", got)
        plan = str([tuple(r) for r in self.conn.execute(
            "EXPLAIN QUERY PLAN SELECT * FROM lessons WHERE makeup_of = 1")])
        self.assertIn("ix_lessons_makeup", plan)

    def test_verify_chain_still_finds_every_tampered_field(self):
        for (name,) in self.conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger' "
                                         "AND tbl_name = 'audit_logs'").fetchall():
            self.conn.execute(f"DROP TRIGGER {name}")
        ids = [r[0] for r in self.conn.execute("SELECT id FROM audit_logs ORDER BY id")]
        target = ids[len(ids) // 2]
        for col in ("ts", "action", "entity", "after_json", "summary", "hash", "prev_hash"):
            old = self.conn.execute(f"SELECT {col} FROM audit_logs WHERE id = ?", (target,)).fetchone()[0]
            self.conn.execute(f"UPDATE audit_logs SET {col} = 'x' WHERE id = ?", (target,))
            self.assertEqual(audit.verify_chain(self.conn), target, col)
            self.conn.execute(f"UPDATE audit_logs SET {col} = ? WHERE id = ?", (old, target))
        self.assertIsNone(audit.verify_chain(self.conn))
        self.assertIsNone(audit.verify_chain(self.conn, last=3))

    def test_teacher_colours_do_not_repeat(self):
        colours = [people.teacher_color(i) for i in range(1, 61)]
        self.assertEqual(len(set(colours)), 60)
        self.assertTrue(all(len(c) == 7 and int(c[1:], 16) >= 0 for c in colours))


@unittest.skipUnless(OFFSCREEN, "需要 offscreen Qt")
class TestCalendar119(Base119):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def lesson(self, slot, day=D):
        return lessons.schedule_lesson(self.conn, self.staff, self.enr, day, slot, self.room_a, now=T0)

    def page(self, now, mode="week"):
        from ui.calendar_page import CalendarPage
        p = mock.patch("scs.clock.now", return_value=now)
        p.start()
        self.addCleanup(p.stop)
        w = CalendarPage(self.conn, lambda: self.staff)
        w.resize(1300, 900)
        w.show()
        w.set_mode(mode, now.date())
        self.app.processEvents()
        self.addCleanup(w.close)
        return w

    def chips(self, page):
        from ui.calendar_page import LessonChip
        return {c.lesson_id: c for c in page.findChildren(LessonChip)}

    def test_chip_states_and_teacher_colour(self):
        a, b, c, d = (self.lesson(s) for s in ("13:30", "14:30", "15:30", "16:30"))
        people.update_teacher(self.conn, self.admin, self.teacher, color="#123456", now=T0)
        when = datetime(2026, 12, 3, 13, 40)
        attendance.check_in(self.conn, self.staff, a, "student", now=when)
        attendance.check_in(self.conn, self.staff, b, "student", now=when.replace(hour=14))
        attendance.check_in(self.conn, self.staff, b, "teacher", now=when.replace(hour=14))
        self.conn.execute("UPDATE lessons SET status = 'leave' WHERE id = ?", (c,))
        chips = self.chips(self.page(datetime(2026, 12, 3, 15, 0)))
        self.assertEqual({k: (x.veil, x.cross) for k, x in chips.items()},
                         {a: (False, False), b: (True, False), c: (False, True), d: (False, False)})
        self.assertEqual({x.color.name() for x in chips.values()}, {"#123456"})       # 底色只看老師，不看狀態
        self.assertIn("請假", chips[c].text())
        img = chips[c].grab().toImage()                                               # 紅叉真的畫在正中央
        mid = img.pixelColor(img.width() // 2, img.height() // 2)
        self.assertGreater(mid.red(), 180)
        self.assertLess(mid.green(), 90)

    def test_today_lines_and_now_line(self):
        self.lesson("14:30")
        p = self.page(datetime(2026, 12, 3, 15, 0))
        t = p.table
        left, right, up, down = p.today_lines
        x, w = t.columnViewportPosition(3), t.columnWidth(3)
        self.assertTrue(left.isVisible() and right.isVisible())
        self.assertFalse(up.isVisible())
        self.assertAlmostEqual(left.x(), x, delta=2)
        self.assertAlmostEqual(right.geometry().right(), x + w, delta=3)
        row = lessons.slots(self.conn).index("14:30")
        mid = t.rowViewportPosition(row) + t.rowHeight(row) / 2
        self.assertAlmostEqual(p.now_line.y(), mid, delta=2)                          # 15:00＝這一節的一半
        self.assertEqual(p.now_label.text(), "15:00")
        with mock.patch("scs.clock.now", return_value=datetime(2026, 12, 3, 15, 15)):
            p.tick_now()
        self.assertGreater(p.now_line.y(), mid + 5)                                   # 時間過了，紅線往下
        t.setColumnWidth(0, t.columnWidth(0) + 60)                                    # 拖欄寬：藍線跟著移動
        self.assertAlmostEqual(left.x(), t.columnViewportPosition(3), delta=2)
        p.shift(1)                                                                    # 下一週沒有今天
        self.assertFalse(left.isVisible() or p.now_line.isVisible() or p.now_label.isVisible())
        p.set_mode("day", date(2026, 12, 3))
        self.assertTrue(p.now_line.isVisible())
        p.set_mode("month")
        self.assertTrue(up.isVisible() and down.isVisible())
        self.assertFalse(p.now_line.isVisible())

    def test_no_now_line_outside_hours_and_redraw_after_midnight(self):
        p = self.page(datetime(2026, 12, 3, 7, 0))
        self.assertFalse(p.now_line.isVisible())
        self.assertTrue(p.today_lines[0].isVisible())
        with mock.patch("scs.clock.now", return_value=datetime(2026, 12, 4, 0, 1)):
            p.tick_now()
            self.assertEqual(p.table.horizontalHeader().highlight, 4)

    def test_marks_do_not_block_mouse(self):
        from PySide6.QtCore import Qt
        p = self.page(datetime(2026, 12, 3, 15, 0))
        for w in (*p.today_lines, p.now_line, p.now_bold, p.now_label):
            self.assertTrue(w.testAttribute(Qt.WA_TransparentForMouseEvents))

    def test_manager_resets_password_from_admin_page(self):
        from ui.admin_page import AdminPage
        from ui.people_pages import FormDialog
        p = AdminPage(self.conn, lambda: self.manager)
        p.select_tab("職員密碼")
        self.assertEqual([u["username"] for u in p.user_rows], ["amy"])               # 看不到管理員以上的帳號
        p.users.selectRow(0)

        def fill_in(dlg):
            dlg.w["p1"].setText(NEW_PW)
            dlg.w["p2"].setText(NEW_PW)
            return FormDialog.Accepted
        with mock.patch.object(FormDialog, "exec", fill_in), mock.patch("ui.alerts.info"), \
                mock.patch("ui.alerts.confirm_critical", return_value=MANAGER_PW):
            p.reset_password()
        auth.login(self.conn, "amy", NEW_PW, now=T0)

    def test_student_list_loads_more_and_keeps_selection(self):
        from ui import people_pages
        for i in range(12):
            people.create_student(self.conn, self.staff, f"學生{i:02d}", "2012-05-01", now=T0)
        with mock.patch.object(people_pages, "STUDENT_PAGE", 5):
            p = people_pages.StudentsPage(self.conn, lambda: self.staff)
            self.assertEqual((p.table.rowCount(), p.count.text()), (5, "共 13 人"))
            p.maybe_load_more(p.table.verticalScrollBar().maximum())
            self.assertEqual(p.table.rowCount(), 10)
            p.table.selectRow(8)
            who = p.current()["id"]
            p.refresh()
            self.assertEqual(p.current()["id"], who)
            p.maybe_load_more(p.table.verticalScrollBar().maximum())
            self.assertEqual(p.table.rowCount(), 13)
            names = [p.table.item(i, 0).text() for i in range(13)]
            self.assertEqual(names, [r["name"] for r in p.rows])

    def test_activity_is_tracked_in_dialogs(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QLineEdit, QVBoxLayout
        from ui.main_window import ActivityFilter
        from ui.util import Dialog
        act = ActivityFilter()
        d = Dialog()
        box = QLineEdit()
        QVBoxLayout(d).addWidget(box)
        d.show()
        act.watch(d.windowHandle())
        act.last = datetime(2000, 1, 1)
        QTest.keyClick(d.windowHandle(), Qt.Key_A)
        self.assertGreater(act.last, datetime(2001, 1, 1))                            # 在對話框打字不算閒置
        d.close()


@unittest.skipUnless(OFFSCREEN, "需要 offscreen Qt")
class TestReport119(Base119):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def file_db(self, folder):
        """把測試資料搬到檔案資料庫（另一個程序才打得開）。"""
        path = Path(folder) / "scs.db"
        out = db.connect(path)
        self.conn.backup(out)
        self.addCleanup(out.close)
        return out

    def run_job(self, conn, path, command=None):
        from PySide6.QtCore import QEventLoop, QTimer
        from ui import report_job
        job = report_job.MonthJob(conn, {"year": 2026, "month": 12, "path": str(path), "generated_by": "測試",
                                         "now": "2026-12-20 10:00:00"}, report_lock.keys(conn))
        out, loop = [], QEventLoop()
        job.done.connect(lambda e: (out.append(e), loop.quit()))
        QTimer.singleShot(60_000, loop.quit)
        with mock.patch.object(report_job, "command", return_value=command or report_job.command()):
            job.start()
            loop.exec()
        return out, job.fallback

    def test_month_report_in_another_process(self):
        from scs import pdfcrypt
        lessons.schedule_lesson(self.conn, self.staff, self.enr, D, "14:30", self.room_a, now=T0)
        with tempfile.TemporaryDirectory() as d:
            conn = self.file_db(d)
            path = Path(d) / "月報 測試.pdf"
            self.assertEqual(self.run_job(conn, path), ([""], ""))                    # 真的是子程序做的
            raw = path.read_bytes()
            self.assertTrue(pdfcrypt.is_encrypted(raw) and pdfcrypt.check_password(raw, ADMIN_PW))
            self.assertEqual([p.name for p in Path(d).glob("*.tmp")], [])
            conn.close()

    def test_falls_back_when_child_fails(self):
        import sys
        with tempfile.TemporaryDirectory() as d:
            conn = self.file_db(d)
            for i, cmd in enumerate(((str(Path(d) / "沒有這個程式"), []), (sys.executable, ["-c", "raise SystemExit(5)"]))):
                path = Path(d) / f"{i}.pdf"
                out, why = self.run_job(conn, path, cmd)
                self.assertEqual(out, [""])
                self.assertTrue(why)
                self.assertTrue(path.exists())
            out, _ = self.run_job(conn, Path(d) / "沒有資料夾" / "x.pdf")
            self.assertTrue(out[0])                                                   # 寫不進去：回報錯誤
            conn.close()

    def test_grid_wraps_long_notes_and_keeps_every_lesson(self):
        from ui.pdf import report_to_pdf
        ids = [lessons.schedule_lesson(self.conn, self.staff, self.enr, D, s, self.room_a, now=T0)
               for s in ("13:30", "14:30")]
        self.conn.execute("UPDATE lessons SET status_note = ? WHERE id = ?", ("<很長>&備註" * 900, ids[0]))
        rep = data.monthly_report(self.conn, 2026, 12, now=T0)
        parts = render.monthly_parts(rep)
        grid = next(p for p in parts if isinstance(p, render.Grid))
        self.assertEqual(len(grid.rows), 2)
        self.assertIn("&lt;很長&gt;", render.monthly_html(rep))
        with tempfile.TemporaryDirectory() as d:
            sizes = []
            for note in ("短", "<很長>&備註" * 900):
                grid.rows[0][-1] = [(note, "muted")]
                f = Path(d) / "a.pdf"
                report_to_pdf(parts, f, landscape=True)
                sizes.append(f.read_bytes().count(b"/Type /Page\n"))
            self.assertGreater(sizes[1], sizes[0] + 1)                                # 太長就接到下一頁，不會切掉

    def test_backup_runs_in_background(self):
        import time
        from ui.main_window import ActivityFilter, MainWindow
        with tempfile.TemporaryDirectory() as d:
            conn = self.file_db(d)
            w = MainWindow(conn, self.staff, ActivityFilter())
            w.daily_backup()
            w.daily_backup()                                                          # 進行中不會再做一份
            end = time.time() + 20
            while w.backup_thread is not None and time.time() < end:
                self.app.processEvents()
                time.sleep(0.01)
            self.assertEqual(len(list(backup.daily_dir(conn).glob("*.db"))), 1)
            self.assertFalse(backup.daily_due(conn))
            db.set_setting(conn, "backup_last_at", "2026-01-01 00:00:00")
            w.daily_backup(datetime(2027, 1, 1, 9, 0))
            w.close()                                                                 # 還沒做完就關：等它做完
            self.assertEqual(db.get_setting(conn, "backup_last_at"), "2027-01-01 09:00:00")
            conn.close()


if __name__ == "__main__":
    unittest.main()
