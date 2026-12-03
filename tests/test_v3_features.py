"""v0.3：團室租借、交接事項、報表剩餘堂數、每月自動匯出總表、模擬資料。"""
import os
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

from scs import db, guard
from scs.errors import ConflictError, PermissionDenied, ValidationError
from scs.reports import data, render
from scs.services import handover, lessons, people, rentals
from tests.helpers import T0, Base

try:
    from PySide6.QtWidgets import QApplication
except ImportError:  # pragma: no cover
    QApplication = None


class RentalBase(Base):
    def setUp(self):
        super().setUp()
        self.band = people.create_room(self.conn, self.admin, "練團室 1", "amp,drum", now=T0, kind="band")


class TestRentals(RentalBase):
    def rent(self, d="2026-12-05", start="18:30", hours=2, room=None, **kw):
        return rentals.create_rental(self.conn, self.staff, room or self.band, d, start, hours, "王先生",
                                     "0912-345-678", note="夜行者樂團", now=T0, **kw)

    def test_create_and_overlap(self):
        rid = self.rent()
        r = rentals.get_rental(self.conn, rid)
        self.assertEqual((r["hours"], r["attended"], r["status"]), (2, None, "booked"))
        with self.assertRaises(ConflictError):          # 19:30 與 18:30–20:30 重疊
            self.rent(start="19:30", hours=1)
        self.rent(start="16:30", hours=2)                # 16:30–18:30 剛好接上，不重疊

    def test_requires_name_phone_band_room_and_business_hours(self):
        with self.assertRaises(ValidationError):
            rentals.create_rental(self.conn, self.staff, self.band, "2026-12-05", "18:30", 1, "", "0912345678", now=T0)
        with self.assertRaises(ValidationError):
            rentals.create_rental(self.conn, self.staff, self.band, "2026-12-05", "18:30", 1, "王", "123", now=T0)
        with self.assertRaises(ConflictError):          # 一般教室不能租
            self.rent(room=self.room_a)
        with self.assertRaises(ValidationError):         # 19:30 開始租 3 小時超過營業時段
            self.rent(start="19:30", hours=3)

    def test_lessons_and_rentals_block_each_other(self):
        self.rent(d="2026-12-03", start="14:30", hours=1)
        with self.assertRaises(ConflictError) as e:
            lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-03", "14:30", self.band, now=T0)
        self.assertIn("已租給", str(e.exception.reasons))
        lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-03", "15:30", self.band, now=T0)
        with self.assertRaises(ConflictError):
            self.rent(d="2026-12-03", start="15:30", hours=1)

    def test_attended_cancel_update(self):
        rid = self.rent(d="2026-12-01", start="11:30", hours=1)
        future = self.rent(d="2026-12-09")
        with self.assertRaises(ValidationError):         # 還沒到的租借不能勾
            rentals.set_attended(self.conn, self.staff, future, True, now=T0)
        rentals.set_attended(self.conn, self.staff, rid, True, now=T0)
        self.assertEqual(rentals.get_rental(self.conn, rid)["attended"], 1)
        with self.assertRaises(ValidationError):         # 已確認到場的不能取消
            rentals.cancel_rental(self.conn, self.staff, rid, "改期", now=T0)
        rentals.update_rental(self.conn, self.staff, future, start_time="15:30", hours=3, now=T0)
        self.assertEqual(rentals.get_rental(self.conn, future)["hours"], 3)
        rentals.cancel_rental(self.conn, self.staff, future, "改期", now=T0)
        self.assertEqual(rentals.get_rental(self.conn, future)["status"], "cancelled")
        self.rent(d="2026-12-09")                        # 取消後時段可再租

    def test_monthly_report_lists_rentals(self):
        a = self.rent(d="2026-12-01", start="11:30", hours=2)
        b = self.rent(d="2026-12-01", start="14:30", hours=1)
        rentals.set_attended(self.conn, self.staff, a, True, now=T0)
        rentals.set_attended(self.conn, self.staff, b, False, now=datetime(2026, 12, 1, 16, 0))
        rep = data.monthly_report(self.conn, 2026, 12, now=datetime(2026, 12, 2, 9, 0))
        self.assertEqual((rep["rental_totals"]["attended"], rep["rental_totals"]["no_show"],
                          rep["rental_totals"]["hours"]), (1, 1, 2))
        html = render.monthly_html(rep)
        self.assertIn("練團室租借", html)
        self.assertIn("0912-345-678", html)

    def test_room_kind_switch(self):
        self.rent(d="2026-12-09")
        with self.assertRaises(ValidationError):         # 有未來租借不能改回一般教室
            people.set_room_kind(self.conn, self.admin, self.band, "lesson", now=T0)
        people.set_room_kind(self.conn, self.admin, self.room_a, "band", now=T0)
        with self.assertRaises(PermissionDenied):
            people.set_room_kind(self.conn, self.staff, self.room_a, "lesson", now=T0)


class TestHandover(Base):
    def test_add_done_delete(self):
        nid = handover.add_note(self.conn, self.staff, "冷氣遙控器在抽屜", now=T0)
        self.assertEqual(handover.open_count(self.conn), 1)
        handover.set_done(self.conn, self.admin, nid, True, now=T0)
        self.assertEqual(handover.open_count(self.conn), 0)
        self.assertEqual(len(handover.list_notes(self.conn, now=T0)), 1)            # 已完成仍顯示 7 天
        self.assertEqual(len(handover.list_notes(self.conn, now=datetime(2026, 12, 20))), 0)
        other = handover.add_note(self.conn, self.admin, "老闆寫的", now=T0)
        with self.assertRaises(PermissionDenied):                                 # 職員不能刪別人的
            handover.delete_note(self.conn, self.staff, other, now=T0)
        handover.delete_note(self.conn, self.staff, nid, now=T0)
        with self.assertRaises(ValidationError):
            handover.add_note(self.conn, self.staff, "   ", now=T0)


class TestRemainingInReports(Base):
    def test_details_and_week_show_remaining(self):
        from scs.services import attendance
        lid = lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-01", "10:30", self.room_a, now=T0)
        lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-03", "10:30", self.room_a, now=T0)
        at = datetime(2026, 12, 1, 10, 40)
        attendance.check_in(self.conn, self.staff, lid, "student", now=at)
        attendance.check_in(self.conn, self.staff, lid, "teacher", now=at)
        rep = data.monthly_report(self.conn, 2026, 12, now=datetime(2026, 12, 2, 9, 0))
        self.assertEqual({d["remaining"] for d in rep["details"]}, {3})            # 4 堂用掉 1 堂
        self.assertIn("剩餘堂數", render.monthly_html(rep))
        w = data.teacher_week(self.conn, self.teacher, "2026-12-01", today=date(2026, 12, 2))
        self.assertIn("剩 <b>3</b> 堂", render.week_html(w))


@unittest.skipIf(QApplication is None, "未安裝 PySide6")
class TestHistoryExport(Base):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def test_months_due_and_export(self):
        from ui import history
        self.assertEqual(history.months_due(self.conn, date(2026, 12, 1)), [(2026, 11)])   # 第一次只匯出上個月
        db.set_setting(self.conn, "history_last_month", "2026-09")
        self.assertEqual(history.months_due(self.conn, date(2027, 1, 3)), [(2026, 10), (2026, 11), (2026, 12)])
        with tempfile.TemporaryDirectory() as d:
            conn = db.connect(os.path.join(d, "scs.db"))
            from tests.test_v7_features import _set_pw_direct
            _set_pw_direct(conn, "hist-pass-1")          # v0.7 起要先設定報表密碼
            paths = history.export_due(conn, datetime(2027, 1, 2, 9, 0))
            self.assertEqual([p.name for p in paths], ["2026年12月_總表.pdf"])
            self.assertEqual(paths[0].parent.name, "history")
            self.assertEqual(paths[0].read_bytes()[:5], b"%PDF-")
            self.assertEqual(history.export_due(conn, datetime(2027, 1, 20, 9, 0)), [])    # 同月不重複
            self.assertEqual(len(history.export_due(conn, datetime(2027, 3, 1, 9, 0))), 2)  # 補 1、2 月
            conn.close()
            sim = db.connect(os.path.join(d, "simulation.db"))
            self.assertEqual(history.history_dir(sim).name, "history_simulation")
            sim.close()


class TestSimulation(unittest.TestCase):
    """產生完整模擬資料（約 10 秒）。"""

    @classmethod
    def setUpClass(cls):
        from scs import simulate
        cls.tmp = tempfile.TemporaryDirectory()
        cls.path = Path(cls.tmp.name) / "simulation.db"
        cls.now = datetime(2026, 12, 1, 16, 0)
        cls.stats = simulate.generate(cls.path, now=cls.now)
        cls.conn = db.connect(cls.path)

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()
        cls.tmp.cleanup()

    def q(self, sql, *a):
        return self.conn.execute(sql, a).fetchone()[0]

    def test_volume(self):
        self.assertEqual(self.stats["students"], 1000)
        self.assertEqual(self.stats["teachers"], 20)
        self.assertGreater(self.stats["lessons"], 3000)
        self.assertGreater(self.stats["rentals"], 50)

    def test_every_scenario_present(self):
        from scs.simulate import ACTIVE_SCENARIOS, FORMER_SCENARIOS
        notes = {r[0] for r in self.conn.execute("SELECT note FROM students")}
        for sc in ACTIVE_SCENARIOS + [s for s, _ in FORMER_SCENARIOS]:
            self.assertIn(f"模擬情境：{sc}", notes)

    def test_states_cover_rules(self):
        self.assertGreater(self.q("SELECT COUNT(*) FROM lessons WHERE status = 'absent'"), 0)
        self.assertGreater(self.q("SELECT COUNT(*) FROM lessons WHERE makeup_of IS NOT NULL"), 0)
        self.assertGreater(self.q("SELECT COUNT(*) FROM leave_requests WHERE is_in_advance = 0"), 0)
        for st in ("pending", "approved", "rejected"):
            self.assertGreater(self.q("SELECT COUNT(*) FROM payment_extensions WHERE status = ?", st), 0, st)
        self.assertEqual(self.q("SELECT COUNT(*) FROM daily_reviews WHERE is_late = 1"), 1)
        self.assertGreater(self.q("SELECT COUNT(*) FROM students WHERE archived_at IS NOT NULL"), 100)
        self.assertGreater(self.q("SELECT COUNT(*) FROM rentals WHERE attended = 0"), 0)
        self.assertGreater(self.q("SELECT COUNT(*) FROM handover_notes WHERE done_at IS NULL"), 0)
        self.assertEqual(self.q("SELECT COUNT(*) FROM users"), 4)

    def test_system_usable_after_generation(self):
        st = guard.status(self.conn, self.now)
        self.assertEqual(st.overdue_days, [])            # 只有今天還沒核對
        self.assertFalse(self.q("SELECT COUNT(*) FROM daily_reviews WHERE review_date = ?", self.now.date().isoformat()))
        from scs import audit
        self.assertIsNone(audit.verify_chain(self.conn))
        rep = data.monthly_report(self.conn, 2026, 11, now=self.now)
        self.assertGreater(len(rep["details"]), 1000)
        self.assertGreater(len(render.monthly_html(rep)), 10000)


@unittest.skipIf(QApplication is None, "未安裝 PySide6")
class TestV3Screens(RentalBase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def test_pages_and_calendar_show_rentals(self):
        from ui.calendar_page import CalendarPage, RentalChip
        from ui.main_window import ActivityFilter, MainWindow
        rid = rentals.create_rental(self.conn, self.staff, self.band, "2026-12-03", "18:30", 2, "王先生", "0912345678",
                                    now=T0)
        page = CalendarPage(self.conn, lambda: self.staff)
        page.set_mode("day", date(2026, 12, 3))
        heads = [page.table.horizontalHeaderItem(i).text() for i in range(page.table.columnCount())]
        col = heads.index("練團室 1")
        sl = lessons.slots(self.conn)
        for k in (0, 1):     # 兩小時 → 兩個時段都有方塊
            chip = page.table.cellWidget(sl.index("18:30") + k, col).findChild(RentalChip)
            self.assertEqual(chip.rental_id, rid)
        page.set_mode("week", date(2026, 12, 3))
        self.assertIsNotNone(page.table.cellWidget(sl.index("18:30"), 3).findChild(RentalChip))
        page.f_teacher.setCurrentIndex(1)                 # 依老師篩選時不顯示租借
        self.assertIsNone(page.table.cellWidget(sl.index("18:30"), 3))

        w = MainWindow(self.conn, self.staff, ActivityFilter())
        names = [n for n, _ in w.pages]
        self.assertIn("交接事項", names)
        self.assertNotIn("團室租借", names)          # v0.4：團室租借改放在日曆上方
        hp = dict(w.pages)["交接事項"]
        hp.editor.setPlainText("明天早班請先換零錢")
        hp.add()
        self.assertEqual(handover.open_count(self.conn), 1)
        w.update_status()
        self.assertIn("交接事項（1）", [w.nav.item(i).text() for i in range(w.nav.count())])
        from ui.rentals_page import RentalsPage
        rp = RentalsPage(self.conn, lambda: self.staff)
        rp.anchor = date(2026, 12, 3)
        rp.refresh()
        self.assertEqual(rp.table.rowCount(), 1)
        w.close()

    def test_rental_dialog_saves(self):
        from ui.rentals_page import RentalDialog
        from unittest import mock
        d = RentalDialog(self.conn, self.staff, day=date(2026, 12, 4), slot="17:30", room_id=self.band)
        d.name.setText("林小姐")
        d.phone.setText("0922-111-222")
        with mock.patch("ui.alerts.info"):
            d.save()
        self.assertTrue(d.changed)
        r = rentals.rentals_between(self.conn, "2026-12-04", "2026-12-04")[0]
        self.assertEqual((r["renter_name"], r["start_time"], r["hours"]), ("林小姐", "17:30", 2))


if __name__ == "__main__":
    unittest.main()
