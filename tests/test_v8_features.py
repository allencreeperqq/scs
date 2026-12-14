"""v0.8：授權使用契約、開發者停止更新維護（仍可使用）、報表密碼＝最高管理員密碼、線上更新、救援碼、時間鎖定自行解除。"""
import hashlib
import http.server
import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import scs.license as lic
from scs import agreement, audit, auth, db, guard, pdfcrypt, update_feed
from scs.errors import PermissionDenied
from scs.reports import data, render
from scs.services import report_lock
from tests.helpers import ADMIN_PW, STAFF_PW, T0, Base
from tools.license_tool import set_all_ended, Registry, build_crl, set_revoked, sign

try:
    from PySide6.QtWidgets import QApplication
except ImportError:  # pragma: no cover
    QApplication = None

MANAGER_PW = "manager-pass-1"


def _qt():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


class TestReportKeysFollowRootPassword(Base):
    def summaries(self):          # 最高管理員的動作不會出現在月報摘要，直接查稽核紀錄
        return [r[0] for r in self.conn.execute("SELECT summary FROM audit_logs")]

    def test_keys_created_with_root_and_follow_password_changes(self):
        k = report_lock.keys(self.conn)
        self.assertIsNotNone(k)
        self.assertTrue(pdfcrypt.keys_match(k, ADMIN_PW))
        self.assertFalse(pdfcrypt.keys_match(k, STAFF_PW))
        # 職員、管理員登入不會改變金鑰；最高管理員用同一個密碼登入也不會
        auth.create_user(self.conn, self.admin, "mgr", "王經理", MANAGER_PW, role="manager", now=T0)
        auth.login(self.conn, "mgr", MANAGER_PW, now=T0)
        auth.login(self.conn, "boss", ADMIN_PW, now=T0)
        self.assertEqual(report_lock.keys(self.conn)["U"], k["U"])
        # 最高管理員改密碼 → 之後的報表用新密碼
        later = T0 + timedelta(minutes=5)
        auth.change_password(self.conn, self.admin, ADMIN_PW, "new-root-pass-9", now=later)
        k2 = report_lock.keys(self.conn)
        self.assertTrue(pdfcrypt.keys_match(k2, "new-root-pass-9"))
        self.assertFalse(pdfcrypt.keys_match(k2, ADMIN_PW))
        self.assertIn("報表 PDF 改用最高管理員的新密碼加密", self.summaries())
        # 管理員改自己的密碼不影響
        mgr = auth.login(self.conn, "mgr", MANAGER_PW, now=later)
        auth.change_password(self.conn, mgr, MANAGER_PW, "manager-pass-2", now=later)
        self.assertEqual(report_lock.keys(self.conn)["U"], k2["U"])
        # 資料庫裡沒有密碼明文
        dump = "\n".join(self.conn.iterdump())
        for pw in (ADMIN_PW, "new-root-pass-9"):
            self.assertNotIn(pw, dump)

    def test_support_account_reset_updates_keys(self):                   # v1.1.0：開發者備援帳號
        from scs import support
        key, _ = support.new_key(self.key, lic.machine_id(), now=T0)
        grant = support.unlock(self.conn, key, now=T0 + timedelta(minutes=1))
        support.update_account(self.conn, grant, self.admin.user_id, None, "reset-pass-77", now=T0 + timedelta(minutes=1))
        self.assertTrue(pdfcrypt.keys_match(report_lock.keys(self.conn), "reset-pass-77"))

    def test_upgrade_from_v07_waits_for_root_login(self):
        self.conn.execute("DELETE FROM settings WHERE key = ?", (report_lock.KEY,))
        self.assertFalse(report_lock.is_set(self.conn))
        auth.login(self.conn, "amy", STAFF_PW, now=T0)
        self.assertFalse(report_lock.is_set(self.conn))
        auth.login(self.conn, "boss", ADMIN_PW, now=T0)
        self.assertTrue(report_lock.is_set(self.conn))

    def test_legacy_v07_passwords_still_viewable(self):
        db.set_setting(self.conn, report_lock.LEGACY_KEY, json.dumps([
            {"at": "2026-12-01 10:00:00", "by": "王經理",
             "pw": __import__("base64").b64encode(report_lock._xor("old-report-1".encode())).decode()}]))
        self.assertTrue(report_lock.has_legacy(self.conn))
        auth.create_user(self.conn, self.admin, "mgr", "王經理", MANAGER_PW, role="manager", now=T0)
        mgr = auth.login(self.conn, "mgr", MANAGER_PW, now=T0)
        self.assertEqual([r[2] for r in report_lock.reveal_legacy(self.conn, mgr, MANAGER_PW, now=T0)],
                         ["old-report-1"])
        with self.assertRaises(PermissionDenied):
            report_lock.reveal_legacy(self.conn, self.staff, STAFF_PW, now=T0)


@unittest.skipIf(QApplication is None, "未安裝 PySide6")
class TestRootPasswordPdf(Base):
    @classmethod
    def setUpClass(cls):
        cls.app = _qt()

    def test_staff_export_opens_only_with_root_password(self):
        from ui.pdf import html_to_pdf
        rep = data.monthly_report(self.conn, 2026, 12, generated_by="Amy", now=T0)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "r.pdf")
            html_to_pdf(render.monthly_html(rep), path, landscape=True, keys=report_lock.keys(self.conn))
            raw = open(path, "rb").read()
            self.assertTrue(pdfcrypt.is_encrypted(raw))
            self.assertTrue(pdfcrypt.check_password(raw, ADMIN_PW))
            self.assertFalse(pdfcrypt.check_password(raw, STAFF_PW))
            try:
                from PySide6.QtPdf import QPdfDocument
            except ImportError:      # pragma: no cover
                QPdfDocument = None
            if QPdfDocument is not None:
                doc = QPdfDocument()
                doc.load(path)
                self.assertEqual(doc.error(), QPdfDocument.Error.IncorrectPassword)
                doc2 = QPdfDocument()
                doc2.setPassword(ADMIN_PW)
                doc2.load(path)
                self.assertEqual(doc2.error(), QPdfDocument.Error.None_)
                self.assertIn("報表", doc2.getAllText(0).text())
            # 同一組金鑰加密兩份檔案：內容（IV）不同，但都用同一個密碼打開
            path2 = os.path.join(d, "r2.pdf")
            html_to_pdf(render.monthly_html(rep), path2, landscape=True, keys=report_lock.keys(self.conn))
            raw2 = open(path2, "rb").read()
            self.assertNotEqual(raw, raw2)
            self.assertTrue(pdfcrypt.check_password(raw2, ADMIN_PW))

    def test_history_auto_export_uses_root_password(self):
        from ui import history
        with tempfile.TemporaryDirectory() as d:
            conn = db.connect(os.path.join(d, "scs.db"))
            auth.create_admin(conn, "boss", "老闆", "root-hist-1", now=datetime(2027, 1, 2, 8, 0))
            paths = history.export_due(conn, datetime(2027, 1, 2, 9, 0))
            self.assertTrue(pdfcrypt.check_password(paths[0].read_bytes(), "root-hist-1"))
            conn.close()


class TestAgreement(Base):
    def test_only_root_accepts_and_version_change_asks_again(self):
        self.assertIsNone(agreement.accepted(self.conn))
        with self.assertRaises(PermissionDenied):
            agreement.accept(self.conn, self.staff.user_id, now=T0)
        rec = agreement.accept(self.conn, self.admin.user_id, now=T0)
        self.assertEqual(rec["by"], "老闆")
        self.assertEqual(agreement.accepted(self.conn)["version"], agreement.VERSION)
        self.assertIn(f"最高管理員同意軟體授權使用契約（{agreement.VERSION} 版）",
                      [r[0] for r in self.conn.execute("SELECT summary FROM audit_logs")])
        orig = agreement.VERSION
        try:
            agreement.VERSION = "2099-01-01"
            self.assertIsNone(agreement.accepted(self.conn))
        finally:
            agreement.VERSION = orig

    def test_text_mentions_key_terms(self):
        for words in (lic.ENDED_MESSAGE, "最高管理員之登入密碼加密", "救援碼", "維護狀態清單",
                      "不會上傳任何門市資料", "GitHub", "「設定」頁面下載安裝"):
            self.assertIn(words, agreement.TEXT)
        doc = Path(__file__).resolve().parent.parent / "docs" / "授權使用契約.md"
        self.assertEqual(doc.read_text(encoding="utf-8"), agreement.TEXT)      # 程式內與文件一致


@unittest.skipIf(QApplication is None, "未安裝 PySide6")
class TestAgreementDialog(Base):
    @classmethod
    def setUpClass(cls):
        cls.app = _qt()

    def test_must_scroll_and_tick_before_agree(self):
        from ui.agreement_dialog import AgreementDialog, ensure_accepted
        d = AgreementDialog()
        d.resize(500, 300)
        d.show()
        self.app.processEvents()
        self.assertFalse(d.ok.isEnabled())
        self.assertFalse(d.check.isEnabled())
        bar = d.text.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        bar.setValue(bar.maximum())
        self.app.processEvents()
        self.assertTrue(d.check.isEnabled())
        self.assertFalse(d.ok.isEnabled())
        d.check.setChecked(True)
        self.assertTrue(d.ok.isEnabled())
        d.close()
        # 職員登入不會跳出契約
        self.assertTrue(ensure_accepted(self.conn, self.staff.user_id))
        agreement.accept(self.conn, self.admin.user_id, now=T0)
        self.assertTrue(ensure_accepted(self.conn, self.admin.user_id))


class TestUpdateFeed(Base):
    def feed(self, version="9.9.0", min_runtime=1, url=None, size=100, sha="a" * 64, key=None):
        url = url or f"{update_feed.ALLOWED_PREFIX}v{version}/DreamON-Update-{version}.scsupd"
        return sign(key or self.key, {"type": "update_feed", "version": version, "published_at": "2026-12-11 10:00:00",
                                      "notes": "新功能", "min_runtime": min_runtime,
                                      "package": {"name": "x.scsupd", "url": url, "sha256": sha, "size": size}})

    def test_verify_and_status(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        self.assertIsNotNone(update_feed.verify_feed(self.feed()))
        self.assertIsNone(update_feed.verify_feed(self.feed(key=Ed25519PrivateKey.generate())))    # 偽造
        self.assertIsNone(update_feed.verify_feed(self.feed(url="https://evil.example/x.scsupd")))  # 別的網址
        self.assertIsNone(update_feed.verify_feed(sign(self.key, {"type": "license", "version": "9.9.0"})))
        st = update_feed.status(self.conn, "0.8.0", 1, True)
        self.assertEqual(st["state"], "unknown")
        self.assertTrue(update_feed.record_check(self.conn, self.feed("0.9.0"), now=T0)[0])
        self.assertEqual(update_feed.status(self.conn, "0.8.0", 1, True)["state"], "available")
        self.assertEqual(update_feed.status(self.conn, "0.9.0", 1, True)["state"], "current")
        self.assertEqual(update_feed.status(self.conn, "0.8.0", 1, False)["state"], "ended")
        self.assertEqual(update_feed.status(self.conn, "0.8.0", None, True)["state"], "available")   # 開發模式
        # 舊的資訊不會蓋掉新的；需要新執行環境 → 完整安裝檔
        update_feed.record_check(self.conn, self.feed("0.8.5"), now=T0)
        self.assertEqual(update_feed.latest(self.conn)["version"], "0.9.0")
        update_feed.record_check(self.conn, self.feed("1.0.0", min_runtime=2), now=T0)
        self.assertEqual(update_feed.status(self.conn, "0.8.0", 1, True)["state"], "installer")
        ok, msg = update_feed.record_check(self.conn, error="連線逾時", now=T0)
        self.assertFalse(ok)
        self.assertEqual(update_feed.latest(self.conn)["version"], "1.0.0")    # 失敗不影響已知資訊

    def test_check_package(self):
        data_ = b"x" * 100
        feed = update_feed.verify_feed(self.feed(sha=hashlib.sha256(data_).hexdigest()))
        update_feed.check_package(data_, feed)
        with self.assertRaises(ValueError):
            update_feed.check_package(b"y" * 100, feed)
        with self.assertRaises(ValueError):
            update_feed.check_package(b"x" * 99, feed)

    def test_license_and_updates_use_different_repos(self):
        import scs.license_key as key_mod
        self.assertNotIn("dreamon-license", update_feed.FEED_URL)
        lic_repo = key_mod.REVOCATION_URL or lic.revocation_url()
        self.assertNotIn(update_feed.UPDATE_REPO.split("/")[1], lic_repo or "dreamon-license")


class _Handler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


@unittest.skipIf(QApplication is None, "未安裝 PySide6")
class TestUpdateCheckerOverHttp(Base):
    """用本機 HTTP 伺服器模擬 GitHub：下載更新資訊、下載更新包並核對 SHA-256。"""

    @classmethod
    def setUpClass(cls):
        cls.app = _qt()

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.pkg = b"PK-fake-package" * 1000
        (root / "pkg.scsupd").write_bytes(self.pkg)
        handler = lambda *a, **k: _Handler(*a, directory=str(root), **k)    # noqa: E731
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}/"
        self._orig_prefix = update_feed.ALLOWED_PREFIX
        update_feed.ALLOWED_PREFIX = self.base
        blob = sign(self.key, {"type": "update_feed", "version": "9.0.0", "published_at": "2026-12-11 10:00:00",
                               "notes": "測試", "min_runtime": 1,
                               "package": {"name": "pkg.scsupd", "url": self.base + "pkg.scsupd",
                                           "sha256": hashlib.sha256(self.pkg).hexdigest(), "size": len(self.pkg)}})
        (root / "update.txt").write_text(blob, encoding="utf-8")

    def tearDown(self):
        update_feed.ALLOWED_PREFIX = self._orig_prefix
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()
        super().tearDown()

    def wait(self, signal, ms=10_000):
        from PySide6.QtCore import QEventLoop, QTimer
        out = []
        loop = QEventLoop()
        signal.connect(lambda *a: (out.append(a), loop.quit()))
        QTimer.singleShot(ms, loop.quit)
        return out, loop

    def test_check_and_download(self):
        from ui.update_checker import UpdateChecker
        os.environ.pop("SCS_NO_NETWORK", None)
        try:
            c = UpdateChecker(self.conn, url=self.base + "update.txt")
            out, loop = self.wait(c.checked)
            self.assertTrue(c.check_now())
            loop.exec()
            self.assertEqual(out and out[0][0], True, out)
            self.assertEqual(update_feed.latest(self.conn)["version"], "9.0.0")
            dest = os.path.join(self.tmp.name, "got.scsupd")
            out, loop = self.wait(c.downloaded)
            self.assertTrue(c.download(update_feed.latest(self.conn), dest))
            loop.exec()
            self.assertEqual(out[0], (dest, ""))
            self.assertEqual(Path(dest).read_bytes(), self.pkg)
            # 內容被換掉 → 拒絕
            (Path(self.tmp.name) / "pkg.scsupd").write_bytes(b"X" * len(self.pkg))
            out, loop = self.wait(c.downloaded)
            c.download(update_feed.latest(self.conn), dest + "2")
            loop.exec()
            self.assertEqual(out[0][0], "")
            self.assertIn("不符", out[0][1])
            self.assertFalse(os.path.exists(dest + "2"))
        finally:
            os.environ["SCS_NO_NETWORK"] = "1"


@unittest.skipIf(QApplication is None, "未安裝 PySide6")
class TestEndedLicenseUi(Base):
    @classmethod
    def setUpClass(cls):
        cls.app = _qt()

    def revoke(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        reg = Registry(Path(tmp.name) / "r.json")
        set_all_ended(reg, True)                         # 全部停止更新維護
        when = max(T0, datetime.now()) + timedelta(minutes=5)     # 畫面會用真實時間檢查過一次
        lic.apply_revocation_list(self.conn, build_crl(self.key, reg, now=when)[0], now=when)
        return when

    def test_settings_footer_notice_and_update_blocked(self):
        from unittest import mock
        from ui import alerts, update_install
        from ui.settings_page import SettingsPage
        page = SettingsPage(self.conn, lambda: self.admin)
        self.assertFalse(page.ended_label.isVisibleTo(page))
        later = self.revoke()
        with mock.patch("scs.clock.now", return_value=later):
            page.refresh()
            self.assertEqual(page.ended_label.text(), "開發者已經停止更新維護該系統，本軟體仍可正常使用")
            self.assertTrue(page.ended_label.isVisibleTo(page))
            self.assertIn("開發者已經停止更新維護該系統", page.up_label.text())
            self.assertFalse(page.up_check.isEnabled())
            with mock.patch.object(alerts, "error") as err:
                self.assertFalse(update_install.can_install(page, self.conn, self.admin))
            self.assertIn("開發者已經停止更新維護該系統", str(err.call_args))
            # 全部功能照常
            self.assertFalse(guard.status(self.conn).read_only_for(self.staff))

    def test_main_window_shows_notice_once_then_continues(self):
        from unittest import mock
        from ui import alerts
        from ui.main_window import ActivityFilter, MainWindow
        later = self.revoke()
        with mock.patch("scs.clock.now", return_value=later), mock.patch.object(alerts, "notice") as notice:
            w = MainWindow(self.conn, self.admin, ActivityFilter())
            self.app.processEvents()
            w.update_status()
            self.app.processEvents()
            self.assertEqual(notice.call_count, 1)
            self.assertEqual(notice.call_args[0][1], "開發者已經停止更新維護該系統")
            self.assertIn("本軟體仍可正常使用", notice.call_args[0][2])
            self.assertFalse(w.banner.isVisibleTo(w))           # 不是唯讀模式
            w.close()

    def test_settings_shows_available_update(self):
        from ui.settings_page import SettingsPage
        url = f"{update_feed.ALLOWED_PREFIX}v9.9.0/x.scsupd"
        update_feed.record_check(self.conn, sign(self.key, {
            "type": "update_feed", "version": "9.9.0", "published_at": "2026-12-11 10:00:00", "notes": "好東西",
            "min_runtime": 1, "package": {"name": "x.scsupd", "url": url, "sha256": "a" * 64, "size": 1}}), now=T0)
        page = SettingsPage(self.conn, lambda: self.admin)
        self.assertIn("9.9.0", page.up_label.text())
        self.assertTrue(page.up_install.isVisibleTo(page))
        self.assertTrue(page.up_install.isEnabled())
        agreement.accept(self.conn, self.admin.user_id, now=T0)
        staff_page = SettingsPage(self.conn, lambda: self.staff)     # 老闆出差時職員也能更新、回復
        for b in (staff_page.up_install, staff_page.up_file, staff_page.up_back):
            self.assertTrue(b.isEnabled())
        from types import SimpleNamespace
        from unittest import mock
        with mock.patch("ui.update_install.guard.status",
                        return_value=SimpleNamespace(license=lic.LicenseStatus(lic.VALID))), \
                mock.patch("sys.scs_runtime", 1, create=True):
            from ui import update_install
            self.assertTrue(update_install.can_install(staff_page, self.conn, self.staff))


class TestContractDrivenRules(Base):
    """契約內容與程式行為一致：救援碼、改版不同意仍可使用、停止維護的授權檔可匯入、時間鎖定可自行解除。"""

    def test_rescue_code_resets_root_password_once(self):
        from scs import rescue
        from scs.errors import AuthError, ValidationError
        self.assertFalse(rescue.has_code(self.conn))
        code = rescue.issue(self.conn, self.admin.user_id, now=T0)
        self.assertRegex(code, r"^[A-Z2-9]{5}(-[A-Z2-9]{5}){3}$")
        self.assertNotIn(code, "\n".join(self.conn.iterdump()))           # 只存雜湊
        with self.assertRaises(AuthError):
            rescue.reset_with_code(self.conn, "AAAAA-AAAAA-AAAAA-AAAAA", "new-root-pass-1", now=T0)
        with self.assertRaises(ValidationError):                            # 新密碼太短：不會用掉救援碼
            rescue.reset_with_code(self.conn, code, "short", now=T0)
        later = T0 + timedelta(minutes=1)
        new = rescue.reset_with_code(self.conn, code.lower().replace("-", " "), "new-root-pass-1", now=later)
        self.assertNotEqual(new, code)
        auth.login(self.conn, "boss", "new-root-pass-1", now=later)
        self.assertTrue(pdfcrypt.keys_match(report_lock.keys(self.conn), "new-root-pass-1"))   # 報表改用新密碼
        with self.assertRaises(AuthError):                                  # 舊救援碼作廢
            rescue.reset_with_code(self.conn, code, "another-pass-2", now=later)
        rescue.reset_with_code(self.conn, new, "another-pass-2", now=later)
        with self.assertRaises(PermissionDenied):
            rescue.regenerate(self.conn, self.staff, STAFF_PW, now=later)

    def test_rescue_code_brute_force_waits(self):
        from scs import rescue
        from scs.errors import AuthError
        code = rescue.issue(self.conn, self.admin.user_id, now=T0)
        for _ in range(rescue.FREE_TRIES):
            with self.assertRaises(AuthError):
                rescue.reset_with_code(self.conn, "WRONG-WRONG-WRONG-WRONG", "new-root-pass-1", now=T0)
        with self.assertRaises(AuthError) as cm:          # 正確的也要等
            rescue.reset_with_code(self.conn, code, "new-root-pass-1", now=T0)
        self.assertIn("之後再試", str(cm.exception))
        rescue.reset_with_code(self.conn, code, "new-root-pass-1", now=T0 + timedelta(minutes=2))

    def test_revised_contract_decline_keeps_working_but_blocks_updates(self):
        from unittest import mock
        _qt()
        from ui import agreement_dialog, alerts, update_install
        agreement.accept(self.conn, self.admin.user_id, now=T0)
        orig = agreement.VERSION
        try:
            agreement.VERSION = "2099-01-01"
            with mock.patch.object(agreement_dialog.AgreementDialog, "exec", return_value=0):
                self.assertTrue(agreement_dialog.ensure_accepted(self.conn, self.admin.user_id))    # 改版不同意：照常使用
            with mock.patch.object(alerts, "error") as err, mock.patch("sys.scs_runtime", 1, create=True):
                self.assertFalse(update_install.can_install(None, self.conn, self.staff))
            self.assertIn("契約第九條", str(err.call_args))
            self.conn.execute("DELETE FROM settings WHERE key = ?", (agreement.SETTING,))
            with mock.patch.object(agreement_dialog.AgreementDialog, "exec", return_value=0):
                self.assertFalse(agreement_dialog.ensure_accepted(self.conn, self.admin.user_id))   # 第一次不同意：關閉
        finally:
            agreement.VERSION = orig

    def test_license_marked_ended_can_still_be_imported(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        reg = Registry(Path(tmp.name) / "r.json")
        from tools.license_tool import issue_key
        key, p = issue_key(self.key, reg, "測試教室", lic.machine_id(), now=T0)
        set_revoked(reg, p["license_id"], True)
        lic.apply_revocation_list(self.conn, build_crl(self.key, reg, now=T0)[0], now=T0)
        lic.import_license_key(self.conn, self.admin, key, now=T0)         # 重灌後重新輸入
        st = lic.check(self.conn, T0)
        self.assertTrue(st.ended and st.usable)

    def test_clock_rollback_self_unlock(self):
        from scs.errors import AuthError, ValidationError
        future = datetime(2027, 6, 1, 9, 0)                  # 電腦曾被設成未來
        with db.transaction(self.conn):
            audit.log(self.conn, self.staff.user_id, "x", now=future)
        lic.check(self.conn, future)
        today = T0 + timedelta(hours=1)
        self.assertEqual(lic.check(self.conn, today).state, lic.CLOCK_ROLLBACK)
        self.assertTrue(guard.status(self.conn, today).read_only_for(self.admin))
        self.assertIn("解除鎖定", lic.check(self.conn, today).message)
        with self.assertRaises(PermissionDenied):
            lic.unlock_clock(self.conn, self.staff, STAFF_PW, now=today)
        with self.assertRaises(AuthError):
            lic.unlock_clock(self.conn, self.admin, "wrong", now=today)
        lic.unlock_clock(self.conn, self.admin, ADMIN_PW, now=today)
        self.assertTrue(lic.check(self.conn, today + timedelta(minutes=1)).ok)
        with self.assertRaises(ValidationError):            # 已經沒有鎖定
            lic.unlock_clock(self.conn, self.admin, ADMIN_PW, now=today + timedelta(minutes=2))
        # 解除之後真的把時間調回，仍會被偵測
        self.assertEqual(lic.check(self.conn, today - timedelta(days=3)).state, lic.CLOCK_ROLLBACK)


if __name__ == "__main__":
    unittest.main()
