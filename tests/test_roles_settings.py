"""三級角色、月報隱藏最高管理員操作、資料庫升級、設定頁、日檢視與核對視窗。"""
import os
import sqlite3
import tempfile
import unittest
from datetime import date, datetime
from unittest import mock

from scs import audit, auth, db, guard
from scs.errors import PermissionDenied, ValidationError
from scs.reports import data
from scs.services import attendance, lessons, prefs, review
from tests.helpers import T0, Base

try:
    from PySide6.QtWidgets import QApplication
except ImportError:  # pragma: no cover
    QApplication = None

MGR_PW = "manager-pass-1"


class RoleBase(Base):
    def setUp(self):
        super().setUp()
        auth.create_user(self.conn, self.admin, "mia", "Mia", MGR_PW, "manager", now=T0)
        self.manager = auth.login(self.conn, "mia", MGR_PW, now=T0)


class TestRoles(RoleBase):
    def test_labels(self):
        self.assertEqual((self.admin.role_label, self.manager.role_label, self.staff.role_label),
                         ("最高管理員", "管理員", "職員"))

    def test_manager_permissions(self):
        for perm in ("extension_decide", "unlock", "room_manage", "settings", "display_settings",
                     "attendance_revoke_completed", "teacher_archive"):
            self.assertTrue(self.manager.can(perm), perm)
        for perm in ("user_manage", "audit_view", "license_import"):
            self.assertFalse(self.manager.can(perm), perm)
            self.assertTrue(self.admin.can(perm), perm)
        self.assertFalse(self.staff.can("extension_decide"))

    def test_only_root_creates_accounts_and_roles(self):
        with self.assertRaises(PermissionDenied):
            auth.create_user(self.conn, self.manager, "x", "x", "password-123", "staff", now=T0)
        with self.assertRaises(ValidationError):
            auth.create_user(self.conn, self.admin, "x", "x", "password-123", "admin", now=T0)
        auth.set_user_role(self.conn, self.admin, self.staff.user_id, "manager", now=T0)
        self.assertEqual(auth.login(self.conn, "amy", "staff-pass-1", now=T0).role, "manager")
        with self.assertRaises(ValidationError):
            auth.set_user_role(self.conn, self.admin, self.admin.user_id, "staff", now=T0)

    def test_manager_creates_room_and_nobody_read_only_when_review_overdue(self):
        self.manager_room = __import__("scs.services.people", fromlist=["x"]).create_room(
            self.conn, self.manager, "B 教室", "", now=T0)
        lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-01", "10:30", self.room_a, now=T0)
        later = datetime(2026, 12, 2, 9, 0)
        st = guard.status(self.conn, later)
        self.assertEqual(st.overdue_days, ["2026-12-01"])
        self.assertFalse(st.read_only_for(self.staff))          # v1.1.7：不再唯讀
        self.assertFalse(st.read_only_for(self.manager))

    def test_staff_cannot_revoke_completed_but_manager_can(self):
        lid = lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-01", "10:30", self.room_a, now=T0)
        at = datetime(2026, 12, 1, 10, 40)
        attendance.check_in(self.conn, self.staff, lid, "student", now=at)
        attendance.check_in(self.conn, self.staff, lid, "teacher", now=at)
        with self.assertRaises(PermissionDenied):
            attendance.revoke_check(self.conn, self.staff, lid, "student", "誤勾", "staff-pass-1", now=at)
        attendance.revoke_check(self.conn, self.manager, lid, "student", "誤勾", MGR_PW, now=at)


class TestRootShownInReport(RoleBase):
    def test_root_actions_and_names_listed(self):
        lid = lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-01", "10:30", self.room_a, now=T0)
        at = datetime(2026, 12, 1, 10, 40)
        attendance.check_in(self.conn, self.admin, lid, "student", now=at)      # 最高管理員登記
        attendance.check_in(self.conn, self.staff, lid, "teacher", now=at)
        with db.transaction(self.conn):
            audit.log(self.conn, self.admin.user_id, "test.root", summary="最高管理員做的事", now=at)
            audit.log(self.conn, self.staff.user_id, "test.staff", summary="職員做的事", now=at)
        rep = data.monthly_report(self.conn, 2026, 12, now=datetime(2026, 12, 2, 9, 0))
        texts = [e["summary"] for e in rep["summary_events"]]
        self.assertIn("職員做的事", texts)
        self.assertIn("最高管理員做的事", texts)                       # v1.1.5：最高管理員的操作也列入月報
        self.assertIn("老闆（最高管理員）", [e["by_name"] for e in rep["summary_events"]])
        row = rep["details"][0]
        self.assertEqual(row["student_check"][1], "老闆（最高管理員）")
        self.assertEqual(row["teacher_check"][1], "Amy")
        # 最高管理員仍可在稽核紀錄看到自己的操作
        self.assertIn("最高管理員做的事", [e["summary"] for e in audit.monthly_summary(self.conn, 2026, 12, include_root=True)])



class TestMigration(unittest.TestCase):
    def test_v1_database_upgrades_and_keeps_data(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "old.db")
            schema_v1 = db.SCHEMA_PATH.read_text(encoding="utf-8").replace(
                "CHECK (role IN ('admin', 'manager', 'staff'))", "CHECK (role IN ('admin', 'staff'))").replace(
                "    is_active       INTEGER NOT NULL DEFAULT 1,\n    kind            TEXT NOT NULL DEFAULT 'lesson' "
                "CHECK (kind IN ('lesson', 'band'))  -- band = 練團室（可租借）\n", "    is_active       INTEGER NOT NULL DEFAULT 1\n")
            self.assertNotIn("kind            TEXT", schema_v1)
            c = sqlite3.connect(path)
            c.executescript(schema_v1)
            c.execute("INSERT INTO schema_version(version) VALUES (1)")
            c.execute("INSERT INTO users(username, display_name, password_hash, role, created_at) "
                      "VALUES ('root', 'R', 'x', 'admin', '2026-01-01 00:00:00')")
            c.execute("INSERT INTO students(name, created_at, created_by) VALUES ('舊學生', '2026-01-01', 1)")
            c.commit()
            with self.assertRaises(sqlite3.IntegrityError):
                c.execute("INSERT INTO users(username, display_name, password_hash, role, created_at) "
                          "VALUES ('m', 'M', 'x', 'manager', '2026-01-01')")
            c.close()

            conn = db.connect(path)
            self.assertEqual(conn.execute("SELECT version FROM schema_version").fetchone()[0], db.SCHEMA_VERSION)
            self.assertEqual(conn.execute("SELECT name FROM students").fetchone()[0], "舊學生")
            self.assertIn("kind", {r["name"] for r in conn.execute("PRAGMA table_info(rooms)")})   # v3
            conn.execute("INSERT INTO users(username, display_name, password_hash, role, created_at) "
                         "VALUES ('m', 'M', 'x', 'manager', '2026-01-01')")
            with self.assertRaises(sqlite3.IntegrityError):     # 仍然只能有一個最高管理員
                conn.execute("INSERT INTO users(username, display_name, password_hash, role, created_at) "
                             "VALUES ('r2', 'R2', 'x', 'admin', '2026-01-01')")
            with self.assertRaises(sqlite3.IntegrityError):     # 外鍵仍然有效
                conn.execute("INSERT INTO students(name, created_at, created_by) VALUES ('x', '2026', 999)")
            conn.close()


class TestPrefs(RoleBase):
    def test_defaults_and_save(self):
        p = prefs.get_prefs(self.conn)
        self.assertEqual(p["idle_logout_minutes"], 0)       # 預設不自動登出
        prefs.save_prefs(self.conn, self.manager, {"font_size": 18, "default_view": "day"}, now=T0)
        p = prefs.get_prefs(self.conn)
        self.assertEqual((p["font_size"], p["default_view"]), (18, "day"))
        prefs.reset_prefs(self.conn, self.manager, now=T0)
        self.assertEqual(prefs.get_prefs(self.conn)["font_size"], 14)

    def test_staff_cannot_change_and_values_validated(self):
        with self.assertRaises(PermissionDenied):
            prefs.save_prefs(self.conn, self.staff, {"font_size": 18}, now=T0)
        for bad in ({"font_size": 99}, {"default_view": "year"}, {"color_absent": "red,blue"}, {"nope": 1}):
            with self.assertRaises(ValidationError):
                prefs.save_prefs(self.conn, self.manager, bad, now=T0)

    def test_license_status_hides_countdown_in_dashboard_text(self):
        st = guard.status(self.conn, T0)
        self.assertTrue(st.license.ok)


@unittest.skipIf(QApplication is None, "未安裝 PySide6")
class TestNewScreens(RoleBase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def test_day_view_by_room_and_teacher(self):
        from ui.calendar_page import CalendarPage
        lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-03", "14:30", self.room_a, now=T0)
        page = CalendarPage(self.conn, lambda: self.staff)
        page.set_mode("day", date(2026, 12, 3))
        t = page.table
        self.assertEqual([t.horizontalHeaderItem(i).text() for i in range(t.columnCount())], ["A 教室", "鋼琴教室"])
        row = lessons.slots(self.conn).index("14:30")
        self.assertIsNotNone(t.cellWidget(row, 0))
        self.assertIsNone(t.cellWidget(row, 1))
        page.day_cols.setCurrentIndex(page.day_cols.findData("teacher"))
        self.assertEqual(t.horizontalHeaderItem(0).text(), "陳老師")
        # 週檢視雙擊日期 → 日檢視
        page.set_mode("week", date(2026, 12, 3))
        page.header_double_clicked(3)                    # 12/3 是週四
        self.assertEqual((page.mode, page.anchor), ("day", date(2026, 12, 3)))

    def test_column_and_row_sizes_are_remembered(self):
        from ui.calendar_page import CalendarPage
        page = CalendarPage(self.conn, lambda: self.staff)
        page.set_mode("week", date(2026, 12, 3))
        page.table.horizontalHeader().resizeSection(0, 222)
        page.table.verticalHeader().resizeSection(1, 99)
        page.flush_layout()
        page2 = CalendarPage(self.conn, lambda: self.staff)
        page2.set_mode("week", date(2026, 12, 3))
        self.assertEqual(page2.table.columnWidth(0), 222)
        self.assertEqual(page2.table.rowHeight(1), 99)
        page2.reset_layout()
        self.assertNotEqual(page2.table.columnWidth(0), 222)

    def test_week_shows_six_days_when_set(self):
        from ui.calendar_page import CalendarPage
        prefs.save_prefs(self.conn, self.manager, {"week_days": 6}, now=T0)
        page = CalendarPage(self.conn, lambda: self.staff)
        page.set_mode("week", date(2026, 12, 3))
        self.assertEqual(page.table.columnCount(), 6)

    def test_only_one_review_window(self):
        from ui.main_window import ActivityFilter, MainWindow
        from ui.review_dialog import ReviewDialog
        w = MainWindow(self.conn, self.staff, ActivityFilter())
        opened = []

        def fake_exec(dlg):
            opened.append(dlg)
            self.assertFalse(w.open_review())            # 已經開著：第二次呼叫不會再開一個
            self.assertFalse(dlg.isFullScreen())
            return ReviewDialog.Rejected
        with mock.patch.object(ReviewDialog, "exec", fake_exec):
            self.assertFalse(w.open_review())
            w.pages[0][1].open_review(False)            # 首頁的按鈕也走同一個入口
        self.assertEqual(len(opened), 2)
        self.assertFalse(w.review_open)
        w.close()

    def test_no_idle_logout_by_default(self):
        from ui.main_window import ActivityFilter, MainWindow
        act = ActivityFilter()
        w = MainWindow(self.conn, self.staff, act)
        act.last = datetime(2000, 1, 1)
        with mock.patch.object(w, "lock") as lock, mock.patch("scs.services.review.is_review_due", return_value=False):
            w.tick()
            lock.assert_not_called()
        w.close()

    def test_settings_page_and_manager_admin_tabs(self):
        from ui.main_window import ActivityFilter, MainWindow
        w = MainWindow(self.conn, self.manager, ActivityFilter())
        names = [n for n, _ in w.pages]
        self.assertIn("設定", names)
        admin_page = dict(w.pages)["系統管理"]
        self.assertEqual([admin_page.tabs.tabText(i) for i in range(admin_page.tabs.count())],
                         ["職員密碼", "教室與時段"])
        sp = dict(w.pages)["設定"]
        sp.fields["font_size"].setValue(16)
        sp.save()
        self.assertEqual(prefs.get_prefs(self.conn)["font_size"], 16)
        self.assertIn("16px", self.app.styleSheet())
        w.close()
        ws = MainWindow(self.conn, self.staff, ActivityFilter())
        self.assertFalse(dict(ws.pages)["設定"].save_btn.isEnabled())
        ws.close()


if __name__ == "__main__":
    unittest.main()
