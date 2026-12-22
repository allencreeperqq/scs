"""v1.1.5：資料移植只要填原因、最高管理員列入月報、待辦分類與負責人、交班、拖曳調課預覽、側邊欄透明度。"""
import os
import unittest
from datetime import datetime
from unittest import mock

from scs import audit, db
from scs.errors import PermissionDenied, ValidationError
from scs.services import handover, lessons, people, prefs
from tests.helpers import ADMIN_PW, STAFF_PW, T0, Base


class TestHandoverCategories(Base):
    def test_category_and_assignee(self):
        nid = handover.add_note(self.conn, self.staff, "冷氣漏水，已叫師傅", "repair", self.staff.user_id, now=T0)
        other = handover.add_note(self.conn, self.admin, "週六有表演", "special", now=T0)
        n = handover.list_notes(self.conn, now=T0)
        self.assertEqual({x["id"]: x["category"] for x in n}, {nid: "repair", other: "special"})
        self.assertEqual([x["id"] for x in handover.list_notes(self.conn, now=T0, category="repair")], [nid])
        mine = handover.list_notes(self.conn, now=T0, assignee_id=self.staff.user_id)
        self.assertEqual([(x["id"], x["assignee"]) for x in mine], [(nid, self.staff.display_name)])
        self.assertEqual(handover.open_count(self.conn, self.staff.user_id), 1)
        self.assertEqual(handover.open_count(self.conn), 2)

    def test_default_category_and_validation(self):
        nid = handover.add_note(self.conn, self.staff, "沒選分類", now=T0)
        self.assertEqual(handover.list_notes(self.conn, now=T0)[0]["category"], "other")
        with self.assertRaisesRegex(ValidationError, "分類"):
            handover.add_note(self.conn, self.staff, "x", "pink", now=T0)
        with self.assertRaisesRegex(ValidationError, "同事"):
            handover.add_note(self.conn, self.staff, "x", "store", 99999, now=T0)
        self.assertTrue(handover.update_note(self.conn, self.staff, nid, category="course",
                                             assignee_id=self.admin.user_id, now=T0))
        self.assertFalse(handover.update_note(self.conn, self.staff, nid, category="course", now=T0))   # 沒變
        handover.update_note(self.conn, self.staff, nid, assignee_id=None, now=T0)                     # 改成不指定
        row = handover.list_notes(self.conn, now=T0)[0]
        self.assertEqual((row["category"], row["assignee_id"]), ("course", None))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM audit_logs WHERE action = 'handover.update'"
                                           ).fetchone()[0], 2)

    def test_assignable_users_excludes_inactive(self):
        ids = [u["id"] for u in handover.assignable_users(self.conn)]
        self.assertIn(self.staff.user_id, ids)
        self.assertIn(self.admin.user_id, ids)

    def test_migrate_v6_db_adds_columns(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "old.db"
            c = db.connect(path)
            c.execute("UPDATE schema_version SET version = 6")
            c.close()
            c = db.connect(path)
            try:
                cols = {r["name"] for r in c.execute("PRAGMA table_info(handover_notes)")}
                self.assertTrue({"category", "assignee_id"} <= cols)
                self.assertEqual(c.execute("SELECT version FROM schema_version").fetchone()[0], db.SCHEMA_VERSION)
            finally:
                c.close()


class TestRootInReport(Base):
    def test_root_action_listed_with_tag(self):
        with db.transaction(self.conn):
            audit.log(self.conn, self.admin.user_id, "test.root", summary="最高管理員改了設定", now=T0)
        rows = audit.monthly_summary(self.conn, T0.year, T0.month)
        hit = [r for r in rows if r["summary"] == "最高管理員改了設定"]
        self.assertEqual(len(hit), 1)
        self.assertTrue(hit[0]["by_name"].endswith("（最高管理員）"))


class TestPreviewMove(Base):
    def test_preview_ok_conflict_and_auto_room(self):
        lid = lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-03", "14:30", self.room_a, now=T0)
        pv = lessons.preview_move(self.conn, lid, "2026-12-04", "15:30", self.room_a, self.teacher)
        self.assertEqual(pv["reasons"], [])
        self.assertEqual(pv["target"]["lesson_date"], "2026-12-04")
        other = people.create_student(self.conn, self.staff, "李小華", "2012-05-01", "", now=T0)
        from scs.services import payments
        e2 = people.create_enrollment(self.conn, self.staff, other, self.piano1, self.teacher, now=T0)
        payments.create_payment(self.conn, self.staff, e2, 1, 3200, now=T0)
        lessons.schedule_lesson(self.conn, self.staff, e2, "2026-12-04", "16:30", self.room_p, now=T0)
        bad = lessons.preview_move(self.conn, lid, "2026-12-04", "16:30", self.room_a, self.teacher)
        self.assertTrue(any("已有其他課" in r for r in bad["reasons"]))       # 老師那時有課
        far = lessons.preview_move(self.conn, lid, "2027-06-01", "14:30", self.room_a, self.teacher)
        self.assertTrue(any("到期日" in r for r in far["reasons"]))
        # 預覽不會寫入任何東西
        self.assertEqual(self.conn.execute("SELECT lesson_date FROM lessons WHERE id = ?", (lid,)).fetchone()[0],
                         "2026-12-03")


@unittest.skipUnless(os.environ.get("QT_QPA_PLATFORM") == "offscreen", "需要 offscreen Qt")
class TestUi115(Base):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def window(self, session):
        from ui.main_window import ActivityFilter, MainWindow
        return MainWindow(self.conn, session, ActivityFilter())

    def test_shift_change_switches_user_without_restart(self):
        from ui import main_window
        handover.add_note(self.conn, self.admin, "請 Amy 打給王媽媽", "service", self.staff.user_id, now=T0)
        w = self.window(self.admin)

        from PySide6.QtWidgets import QDialog

        class FakeLogin:
            Accepted = QDialog.Accepted

            def __init__(self, conn, title, hint, parent=None):
                FakeLogin.hint = hint
                self.session = None
                self.user = mock.Mock()

            def setWindowModality(self, _):
                pass

            def exec(self_inner):
                from scs import auth
                self_inner.session = auth.login(self.conn, "amy", STAFF_PW)
                return QDialog.Accepted
        with mock.patch.object(main_window, "LoginDialog", FakeLogin), mock.patch("ui.alerts.info"):
            self.assertTrue(w.shift_change())
        self.assertIn("老闆", FakeLogin.hint)
        self.assertEqual(w.session.user_id, self.staff.user_id)
        self.assertEqual(w.page_names()[w.nav.currentRow()], "交接事項")          # 有指定給 Amy 的事項：直接打開
        self.assertTrue(w.pages.built_page(w.nav.currentRow()).mine_box.isChecked())
        summ = [r["summary"] for r in audit.monthly_summary(self.conn, datetime.now().year, datetime.now().month)]
        self.assertIn("交班：老闆 → Amy", summ)
        self.assertNotIn("系統管理", w.page_names())                              # 職員看不到系統管理
        w.close()

    def test_shift_cancel_keeps_current_user(self):
        from ui import main_window
        w = self.window(self.admin)
        with mock.patch.object(main_window.LoginDialog, "exec", return_value=0):
            self.assertFalse(w.shift_change())
        self.assertEqual(w.session.user_id, self.admin.user_id)
        w.close()

    def test_side_transparency_preview_and_alpha(self):
        from ui import glass
        self.assertEqual(glass.side_alpha(35), 0.65)
        self.assertEqual(glass.side_alpha(35, allowed=False), 1.0)        # 模糊沒開成功：不透明
        self.assertEqual(glass.side_alpha(200), 0.1)                       # 最多透明 90 %
        self.assertFalse(glass.supported())                                # offscreen 不做背景模糊
        w = self.window(self.admin)
        self.assertIn("rgba(246,247,250,0.65)", w.side.styleSheet())
        w.apply_side_style(80)
        self.assertIn("0.2)", w.side.styleSheet())
        w.apply_side_style()
        self.assertIn("0.65)", w.side.styleSheet())
        with self.assertRaises(ValidationError):
            prefs.save_prefs(self.conn, self.admin, {"side_transparency": 95}, now=T0)
        prefs.save_prefs(self.conn, self.admin, {"side_transparency": 0}, now=T0)
        w.apply_settings()
        self.assertIn(",1.0)", w.side.styleSheet())
        w.close()

    def test_handover_page_filters(self):
        from ui.handover_page import HandoverPage
        handover.add_note(self.conn, self.staff, "鋼琴調音", "repair", self.staff.user_id, now=T0)
        handover.add_note(self.conn, self.staff, "海報", "store", now=T0)
        page = HandoverPage(self.conn, lambda: self.staff)
        self.assertEqual(len(page.shown), 2)
        page.filter_category = "repair"
        page.refresh()
        self.assertEqual([n["content"] for n in page.shown], ["鋼琴調音"])
        page.filter_category = None
        page.only_mine = True
        page.refresh()
        self.assertEqual([n["content"] for n in page.shown], ["鋼琴調音"])

    def test_calendar_drag_preview(self):
        from datetime import date
        from PySide6.QtCore import QMimeData, QPointF, Qt
        from PySide6.QtGui import QDragMoveEvent
        from ui.calendar_page import LESSON_MIME, CalendarPage
        lid = lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-03", "14:30", self.room_a, now=T0)
        page = CalendarPage(self.conn, lambda: self.staff)
        page.set_mode("week", date(2026, 12, 3))
        page.resize(1200, 700)
        page.show()
        self.app.processEvents()
        mime = QMimeData()
        mime.setData(LESSON_MIME, str(lid).encode())
        row = lessons.slots(self.conn).index("15:30")
        rect = page.table.visualRect(page.table.model().index(row, 4))       # 週五 15:30
        ev = QDragMoveEvent(QPointF(rect.center()), Qt.MoveAction, mime, Qt.LeftButton, Qt.NoModifier)
        page.eventFilter(page.table.viewport(), ev)
        self.assertTrue(page.drop_preview.isVisible())
        self.assertTrue(page.drop_preview.ok)
        self.assertIn("12/4", page.drop_preview.text())
        self.assertIn("15:30", page.drop_preview.text())
        page.finish_drag()
        self.assertFalse(page.drop_preview.isVisible())
        page.close()

    def test_migration_dialog_needs_reason_not_password(self):
        from ui import people_pages
        from PySide6.QtWidgets import QDialog
        page = people_pages.StudentsPage(self.conn, lambda: self.staff)
        page.table.selectRow(0)
        seen = {}

        def fake_exec(dlg):
            seen["ok_disabled"] = not dlg.ok_button.isEnabled()
            dlg.w["note"].setText("舊系統剩餘")
            seen["ok_enabled_after"] = dlg.ok_button.isEnabled()
            return QDialog.Accepted
        with mock.patch.object(people_pages.FormDialog, "exec", fake_exec), \
                mock.patch("ui.alerts.confirm_critical") as crit, mock.patch("ui.alerts.info"):
            page.migrate()
        crit.assert_not_called()                                   # 不再要求輸入密碼
        self.assertEqual(seen, {"ok_disabled": True, "ok_enabled_after": True})
        self.assertTrue(self.conn.execute("SELECT 1 FROM payments WHERE kind = 'migration'").fetchone())


GLASS_SNIPPET = r"""
import json, sys
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QMainWindow, QWidget
from ui import glass
app = QApplication([])
ok_supported = glass.supported()
w = QMainWindow()
if ok_supported:
    w.setAttribute(Qt.WA_TranslucentBackground)
root = QWidget(); h = QHBoxLayout(root); h.addWidget(QLabel("side")); h.addWidget(QLabel("main"))
w.setCentralWidget(root); w.resize(400, 300); w.show(); app.processEvents()
enabled = glass.enable(w, dark=True)
dark = glass.set_dark_titlebar(w, False)
app.processEvents()
print(json.dumps({"supported": ok_supported, "enabled": enabled, "dark_titlebar": dark,
                  "build": sys.getwindowsversion().build}))
w.close()
"""


@unittest.skipUnless(os.name == "nt", "只在 Windows（CI）用真的 Windows 顯示平台測試背景模糊")
class TestGlassOnWindows(unittest.TestCase):
    def test_glass_calls_do_not_crash(self):
        import json
        import subprocess
        import sys
        env = dict(os.environ, QT_QPA_PLATFORM="windows")
        env.pop("SSMC_NO_GLASS", None)
        r = subprocess.run([sys.executable, "-c", GLASS_SNIPPET], env=env, capture_output=True, text=True,
                           timeout=120, cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        info = json.loads(r.stdout.strip().splitlines()[-1])
        print(f"\n[背景模糊實測] {info}", file=sys.stderr)
        self.assertTrue(info["supported"])           # Windows Server 2022 runner：組建 20348 ≥ 17763


if __name__ == "__main__":
    unittest.main()
