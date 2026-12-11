"""v1.0：資安補強（DreamON_資安補強建議.md 的 S1–S12）。"""
import base64
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import scs.license as lic
from scs import anchor, audit, auth, backup, backup_crypto, db, errlog, pdfcrypt, secretstore, security
from scs.errors import ValidationError
from scs.services import report_lock
from tests.helpers import ADMIN_PW, STAFF_PW, T0, Base


class TestSecretStore(unittest.TestCase):
    def test_roundtrip_and_format(self):
        t = secretstore.protect(b"secret-bytes")
        self.assertTrue(secretstore.is_protected_text(t))
        self.assertEqual(secretstore.unprotect(t), b"secret-bytes")
        with self.assertRaises(secretstore.SecretError):
            secretstore.unprotect("nope:AAAA")

    @unittest.skipUnless(sys.platform == "win32", "只在 Windows 測 DPAPI")
    def test_dpapi_on_windows(self):
        t = secretstore.protect(os.urandom(32))
        self.assertTrue(t.startswith("dpapi:"))
        self.assertEqual(len(secretstore.unprotect(t)), 32)
        raw = base64.b64decode(t.split(":", 1)[1])
        with self.assertRaises(secretstore.SecretError):           # 被改過就解不開
            secretstore.unprotect("dpapi:" + base64.b64encode(raw[:-1] + bytes([raw[-1] ^ 1])).decode())

    def test_dpapi_text_cannot_be_opened_elsewhere(self):
        if sys.platform == "win32":
            self.skipTest("非 Windows 的情境")
        with self.assertRaises(secretstore.SecretError):
            secretstore.unprotect("dpapi:AAAA")


class TestReportKeyProtection(Base):                                  # S1、S2
    def test_new_keys_not_stored_with_fixed_mask(self):
        d = json.loads(db.get_setting(self.conn, report_lock.KEY))
        self.assertNotIn("fk", d)
        self.assertTrue(secretstore.is_protected_text(d["fk2"]))
        if sys.platform == "win32":
            self.assertTrue(d["fk2"].startswith("dpapi:"))

    def test_copied_db_without_dpapi_cannot_recover_key_and_root_login_regenerates(self):
        d = json.loads(db.get_setting(self.conn, report_lock.KEY))
        d["fk2"] = "dpapi:AAAA"                    # 模擬：別台電腦的 DPAPI 資料
        db.set_setting(self.conn, report_lock.KEY, json.dumps(d))
        with mock.patch.object(secretstore, "unprotect", side_effect=secretstore.SecretError("x")):
            self.assertIsNone(report_lock.keys(self.conn))
        self.assertIsNone(report_lock.keys(self.conn) if sys.platform != "win32" else None)
        auth.login(self.conn, "boss", ADMIN_PW, now=T0)
        self.assertTrue(pdfcrypt.keys_match(report_lock.keys(self.conn), ADMIN_PW))

    def test_migrates_v08_mask_and_v07_passwords(self):
        k = report_lock.keys(self.conn)
        d = json.loads(db.get_setting(self.conn, report_lock.KEY))
        d.pop("fk2")
        d["fk"] = secretstore.xor(k["file_key"]).hex()                 # v0.8 舊格式
        db.set_setting(self.conn, report_lock.KEY, json.dumps(d))
        db.set_setting(self.conn, report_lock.LEGACY_KEY, json.dumps([{"at": "2026-12-01 10:00:00", "by": "王經理",
            "pw": base64.b64encode(secretstore.xor(b"old-report-1")).decode()}]))
        self.assertTrue(report_lock.migrate_storage(self.conn, now=T0))
        self.assertFalse(report_lock.migrate_storage(self.conn, now=T0))
        d2 = json.loads(db.get_setting(self.conn, report_lock.KEY))
        self.assertNotIn("fk", d2)
        self.assertEqual(report_lock.keys(self.conn)["file_key"], k["file_key"])
        legacy = json.loads(db.get_setting(self.conn, report_lock.LEGACY_KEY))
        self.assertNotIn("pw", legacy[0])
        auth.create_user(self.conn, self.admin, "mgr", "王經理", "manager-pass-1", role="manager", now=T0)
        mgr = auth.login(self.conn, "mgr", "manager-pass-1", now=T0)
        self.assertEqual(report_lock.reveal_legacy(self.conn, mgr, "manager-pass-1", now=T0)[0][2], "old-report-1")
        self.assertIn("report.key_migrate", [r[0] for r in self.conn.execute("SELECT action FROM audit_logs")])


class TestBackupEncryption(Base):                                     # S4
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.file_conn = db.connect(str(self.dir / "scs.db"))
        auth.create_admin(self.file_conn, "boss", "老闆", ADMIN_PW, now=T0)

    def tearDown(self):
        self.file_conn.close()
        self.tmp.cleanup()
        super().tearDown()

    def test_second_location_is_encrypted_and_restorable_with_password_on_new_pc(self):
        usb = self.dir / "usb"
        path, err = backup.run_daily(self.file_conn, keep=30, extra_dir=str(usb), now=T0)
        self.assertIsNone(err)
        enc = usb / "DreamON備份" / (path.name + ".enc")
        self.assertTrue(enc.exists())
        self.assertFalse((usb / "DreamON備份" / path.name).exists())
        raw = enc.read_bytes()
        self.assertTrue(raw.startswith(backup_crypto.MAGIC))
        self.assertNotIn(b"SQLite format 3", raw)
        self.assertIn(enc, [p for p, _ in backup.list_backups(self.file_conn, str(usb))])
        # 同一台電腦：不需要密碼
        out = self.dir / "same.db"
        backup_crypto.decrypt_file(self.file_conn, enc, out)
        self.assertEqual(backup.inspect_backup(out)["schema_version"], db.SCHEMA_VERSION)
        # 新電腦（另一個資料庫、另一把金鑰）：要做備份當時的最高管理員密碼
        new_pc = db.connect(":memory:")
        with self.assertRaises(backup_crypto.NeedPassword):
            backup_crypto.decrypt_file(new_pc, enc, self.dir / "x.db")
        with self.assertRaises(backup_crypto.NeedPassword):
            backup_crypto.decrypt_file(new_pc, enc, self.dir / "x.db", "wrong-password")
        self.assertFalse((self.dir / "x.db").exists())
        backup_crypto.decrypt_file(new_pc, enc, self.dir / "x.db", ADMIN_PW)
        self.assertEqual((self.dir / "x.db").read_bytes(), path.read_bytes())

    def test_truncated_or_tampered_backup_rejected(self):
        usb = self.dir / "usb"
        path, _ = backup.run_daily(self.file_conn, keep=30, extra_dir=str(usb), now=T0)
        enc = usb / "DreamON備份" / (path.name + ".enc")
        raw = enc.read_bytes()
        bad = self.dir / "bad.enc"
        bad.write_bytes(raw[:-10])
        with self.assertRaises(OSError):
            backup_crypto.decrypt_file(self.file_conn, bad, self.dir / "o.db")
        bad.write_bytes(raw[:-40] + bytes([raw[-40] ^ 1]) + raw[-39:])
        with self.assertRaises(OSError):
            backup_crypto.decrypt_file(self.file_conn, bad, self.dir / "o.db")

    def test_password_change_rewraps_and_old_backup_needs_old_password(self):
        usb = self.dir / "usb"
        path, _ = backup.run_daily(self.file_conn, keep=30, extra_dir=str(usb), now=T0)
        old = usb / "DreamON備份" / (path.name + ".enc")
        root = auth.login(self.file_conn, "boss", ADMIN_PW, now=T0)
        auth.change_password(self.file_conn, root, ADMIN_PW, "new-root-pass-2", now=T0)
        new_pc = db.connect(":memory:")
        backup_crypto.decrypt_file(new_pc, old, self.dir / "a.db", ADMIN_PW)      # 舊備份用舊密碼
        p2, _ = backup.run_daily(self.file_conn, keep=30, extra_dir=str(usb), now=T0 + timedelta(days=1))
        new = usb / "DreamON備份" / (p2.name + ".enc")
        backup_crypto.decrypt_file(new_pc, new, self.dir / "b.db", "new-root-pass-2")
        with self.assertRaises(backup_crypto.NeedPassword):
            backup_crypto.decrypt_file(new_pc, new, self.dir / "c.db", ADMIN_PW)

    def test_without_root_password_yet_copies_plain_with_warning(self):
        self.file_conn.execute("DELETE FROM settings WHERE key IN ('backup_key', 'backup_key_wrap')")
        usb = self.dir / "usb"
        path, err = backup.run_daily(self.file_conn, keep=30, extra_dir=str(usb), now=T0)
        self.assertIn("請最高管理員登入一次", err)
        self.assertTrue((usb / "DreamON備份" / path.name).exists())

    def test_rotation_counts_encrypted_files(self):
        usb = self.dir / "usb"
        for d in range(5):
            backup.run_daily(self.file_conn, keep=3, extra_dir=str(usb), now=T0 + timedelta(days=d))
        self.assertEqual(len(list((usb / "DreamON備份").glob("*.enc"))), 3)


class TestAuditAnchorAndVersionFloor(Base):                           # S5、S6
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.c = db.connect(os.path.join(self.tmp.name, "scs.db"))
        auth.create_admin(self.c, "boss", "老闆", ADMIN_PW, now=T0)
        for i in range(5):
            with db.transaction(self.c):
                audit.log(self.c, None, f"x{i}", now=T0)
        anchor.save(self.c)

    def attacker(self):
        """模擬懂資料庫的人：先拿掉「只能新增」的保護再刪改。"""
        self.c.execute("DROP TRIGGER audit_no_update")
        self.c.execute("DROP TRIGGER audit_no_delete")

    def tearDown(self):
        self.c.close()
        self.tmp.cleanup()
        super().tearDown()

    def test_truncation_detected_and_logged(self):
        self.assertEqual(anchor.startup_check(self.c, now=T0), [])
        self.attacker()
        self.c.execute("DELETE FROM audit_logs WHERE id IN (SELECT id FROM audit_logs ORDER BY id DESC LIMIT 2)")
        self.assertIsNone(audit.verify_chain(self.c))          # 鏈本身仍合法
        found = anchor.startup_check(self.c, now=T0)
        self.assertTrue(any("少了 2 筆" in f for f in found))
        row = self.c.execute("SELECT summary FROM audit_logs WHERE action = 'audit.anchor_mismatch'").fetchone()
        self.assertIn("稽核紀錄可能被刪改", row[0])
        self.assertEqual(anchor.startup_check(self.c, now=T0), [])      # 記錄過後不重複警示

    def test_rewritten_history_detected(self):
        n = anchor.saved(self.c)["count"]
        self.attacker()
        self.c.execute("DELETE FROM audit_logs")
        for i in range(n + 2):                                  # 整條重算、筆數還更多
            with db.transaction(self.c):
                audit.log(self.c, None, f"fake{i}", now=T0)
        self.assertTrue(any("和上次記下的不同" in f for f in anchor.problems(self.c)))

    def test_tail_verify(self):
        self.attacker()
        self.c.execute("UPDATE audit_logs SET summary = 'x' WHERE id = (SELECT MAX(id) FROM audit_logs)")
        self.assertIsNotNone(audit.verify_chain(self.c, last=3))

    @unittest.skipUnless(sys.platform == "win32", "只在 Windows 測登錄檔")
    def test_windows_registry_store(self):
        orig = (anchor.STORE_FILE, anchor.REG_PATH)
        anchor.STORE_FILE, anchor.REG_PATH = None, r"Software\DreamON\AnchorsTest"
        try:
            anchor.save(self.c)
            self.assertEqual(anchor.saved(self.c)["count"], anchor.current(self.c)["count"])
            anchor.clear_version_floor()
            anchor.check_version("2.0.0", "bundled")
            self.assertIn("比這台電腦曾經使用過的 2.0.0 舊", anchor.check_version("1.0.0", "bundled"))
        finally:
            anchor.clear_version_floor()
            import winreg
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, anchor.REG_PATH)
            except OSError:
                pass
            anchor.STORE_FILE, anchor.REG_PATH = orig

    def test_memory_db_has_no_anchor(self):
        anchor.save(self.conn)
        self.assertIsNone(anchor.saved(self.conn))

    def test_version_floor(self):
        anchor.clear_version_floor()
        self.assertIsNone(anchor.check_version("1.0.0", "bundled"))
        self.assertIsNone(anchor.check_version("1.0.1", "update"))
        msg = anchor.check_version("0.7.0", "update")
        self.assertIn("比這台電腦曾經使用過的 1.0.1 舊", msg)
        self.assertIsNone(anchor.check_version("0.7.0", "bundled"))     # 只警示一次
        anchor.clear_version_floor()                                    # 正常的「回復到安裝時的版本」
        self.assertIsNone(anchor.check_version("0.5.0", "bundled"))
        self.assertIsNone(anchor.check_version("0.1.0", "dev"))


class TestSmallFixes(Base):                                           # S7–S10
    def test_old_hashes_upgraded_on_login(self):
        old_n = security._N
        try:
            security._N = 2**10
            weak = security.hash_password("weak-pass-123")
        finally:
            security._N = old_n
        self.conn.execute("UPDATE users SET password_hash = ? WHERE username = 'amy'", (weak,))
        self.assertTrue(security.needs_rehash(weak))
        auth.login(self.conn, "amy", "weak-pass-123", now=T0)
        h = self.conn.execute("SELECT password_hash FROM users WHERE username = 'amy'").fetchone()[0]
        self.assertFalse(security.needs_rehash(h))
        auth.login(self.conn, "amy", "weak-pass-123", now=T0)

    def test_production_scrypt_cost(self):
        import importlib
        src = Path(security.__file__).read_text(encoding="utf-8")
        self.assertIn("_N, _R, _P, _DKLEN = 2**16, 8, 1, 32", src)

    def test_unknown_user_burns_time(self):
        from scs.errors import AuthError
        with mock.patch("scs.auth.burn_time") as burn:
            with self.assertRaises(AuthError):
                auth.login(self.conn, "nobody", "whatever-123", now=T0)
        burn.assert_called_once()

    def test_reset_file_requires_nonce(self):
        from tools.license_tool import sign
        blob = sign(self.key, {"type": "root_reset", "machine": lic.machine_id(),
                               "expires_at": "2099-01-01 00:00:00"})
        with self.assertRaises(ValidationError):
            lic.reset_root_password(self.conn, blob, "new-pass-12345", now=T0)

    def test_windows_without_machine_guid_does_not_use_hostname(self):
        with mock.patch.object(lic.sys, "platform", "win32"), \
                mock.patch.dict(sys.modules, {"winreg": mock.MagicMock(OpenKey=mock.MagicMock(side_effect=OSError))}):
            self.assertEqual(lic._raw_machine_id(), "unknown")

    def test_error_log_masks_personal_data_and_rotates(self):
        text = "學生 王小明 電話 0912-345-678、0912345678、02-27001234 email a.b@example.com 身分證 A123456789"
        m = errlog.mask(text)
        for s in ("0912-345-678", "0912345678", "27001234", "a.b@example.com", "A123456789"):
            self.assertNotIn(s, m)
        self.assertIn("王小明", m)            # 只遮蔽聯絡方式與身分證
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "error.log"
            log.write_bytes(b"x" * (errlog.MAX_BYTES + 1))
            errlog.write(log, "測試", text)
            self.assertTrue((Path(d) / "error.log.1").exists())
            self.assertLess(log.stat().st_size, 1000)
            self.assertNotIn("0912345678", log.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()


class TestCloudLicense(Base):                                         # v1.0.1：雲端授權
    def setUp(self):
        super().setUp()
        from tools.license_tool import Registry
        self.tmp = tempfile.TemporaryDirectory()
        self.reg = Registry(Path(self.tmp.name) / "r.json")
        self.conn.execute("DELETE FROM settings WHERE key = 'license_blob'")

    def tearDown(self):
        self.tmp.cleanup()
        super().tearDown()

    def issue(self, machine, issued=None):
        from tools.license_tool import issue_license, mark_cloud
        _, p = issue_license(self.key, self.reg, "某某音樂教室", None, machine, now=issued or T0)
        return mark_cloud(self.key, self.reg, p["license_id"])

    def bundle(self):
        from tools.license_tool import build_bundle
        return build_bundle(self.key, self.reg, now=T0)[0]

    def test_auto_import_for_this_machine_only(self):
        me = "abcd1234abcd1234"
        self.issue("ffff0000ffff0000")                                  # 別家店
        b = self.bundle()
        self.assertIn("沒有這台電腦", lic.apply_license_bundle(self.conn, b, now=T0, this_machine=me)[1])
        self.assertEqual(lic.check(self.conn, T0, this_machine=me).state, lic.MISSING)
        e = self.issue(me)
        b = self.bundle()
        self.assertNotIn(me, b)                                          # 公開清單沒有機器碼本身
        self.assertNotIn("某某音樂教室".encode().hex(), b)
        import base64 as b64
        for part in json.loads(b64.urlsafe_b64decode(b.split(".")[0] + "==="))["licenses"]:
            self.assertNotIn("某某", b64.urlsafe_b64decode(part.split(".")[0] + "===").decode())
        changed, msg = lic.apply_license_bundle(self.conn, b, now=T0, this_machine=me)
        self.assertTrue(changed, msg)
        st = lic.check(self.conn, T0, this_machine=me)
        self.assertTrue(st.ok)
        self.assertEqual(st.payload["license_id"], e["license_id"])
        self.assertFalse(lic.apply_license_bundle(self.conn, b, now=T0, this_machine=me)[0])     # 不重複
        self.assertTrue(any("自動取得開發者在 GitHub 發布的授權" in (r[0] or "")
                            for r in self.conn.execute("SELECT summary FROM audit_logs")))
        self.assertEqual(lic.check(self.conn, T0, this_machine="0000111122223333").state, lic.WRONG_MACHINE)

    def test_reissued_newer_license_replaces_old(self):
        me = "abcd1234abcd1234"
        self.issue(me)
        lic.apply_license_bundle(self.conn, self.bundle(), now=T0, this_machine=me)
        e2 = self.issue(me, issued=T0 + timedelta(days=3))
        self.assertTrue(lic.apply_license_bundle(self.conn, self.bundle(), now=T0, this_machine=me)[0])
        self.assertEqual(lic.check(self.conn, T0, this_machine=me).payload["license_id"], e2["license_id"])

    def test_forged_bundle_and_unbound_rejected(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from tools.license_tool import sign
        self.issue("abcd1234abcd1234")
        forged = sign(Ed25519PrivateKey.generate(), {"type": "license_bundle", "licenses": []})
        self.assertIn("簽章不符", lic.apply_license_bundle(self.conn, forged, now=T0)[1])
        from tools.license_tool import issue_license, mark_cloud
        _, p = issue_license(self.key, self.reg, "x", None, "*", now=T0)
        with self.assertRaises(SystemExit):
            mark_cloud(self.key, self.reg, p["license_id"])

    def test_cloud_license_safe_on_old_versions(self):
        """v1.0.0 以前的程式不認得 "h:" 雜湊：會當成別台電腦而拒絕，不會變成不綁電腦的授權。"""
        e = self.issue("abcd1234abcd1234")
        p = lic.parse_and_verify(e["cloud_blob"])
        self.assertTrue(p["machine"].startswith("h:"))
        old_check = p["machine"] != "*" and p["machine"] != "abcd1234abcd1234"
        self.assertTrue(old_check)
        lic.import_license(self.conn, self.admin, e["cloud_blob"], now=T0, this_machine="abcd1234abcd1234")
        with self.assertRaises(ValidationError):
            lic.import_license(self.conn, self.admin, e["cloud_blob"], now=T0, this_machine="9999888877776666")

    def test_bundle_url_next_to_revocation_list(self):
        self.assertEqual(lic.license_bundle_url(), "")                   # 測試時沒有設網址
        with mock.patch("scs.license.revocation_url", return_value="https://x.github.io/dreamon-license/revocation.txt"):
            self.assertEqual(lic.license_bundle_url(), "https://x.github.io/dreamon-license/licenses.txt")
