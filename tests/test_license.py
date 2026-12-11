"""授權簽發、撤銷清單、到期提醒與網路隔離。"""
import pathlib
import re
import tempfile
import unittest
from datetime import datetime, timedelta

import scs.license as lic
from scs import guard, audit
from scs.db import get_setting
from scs.errors import ReadOnlyError, ValidationError
from scs.services import people
from tests.helpers import T0, Base
from tools.license_tool import Registry, build_crl, issue_license, set_revoked, sign

ROOT = pathlib.Path(__file__).resolve().parent.parent


class TestRevocation(Base):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.reg = Registry(pathlib.Path(self.tmp.name) / "registry.json")
        blob, self.payload = issue_license(self.key, self.reg, "測試教室", "2027-12-31", now=T0)
        lic.import_license(self.conn, self.admin, blob, now=T0)
        self.lid = self.payload["license_id"]

    def tearDown(self):
        self.tmp.cleanup()
        super().tearDown()

    def crl(self, when):
        return build_crl(self.key, self.reg, now=when)[0]

    def test_revoked_license_stops_maintenance_but_keeps_all_features(self):      # v0.8
        self.assertTrue(lic.check(self.conn, T0).ok)
        set_revoked(self.reg, self.lid, True, "合約終止")
        changed, _ = lic.apply_revocation_list(self.conn, self.crl(T0), now=T0)
        self.assertTrue(changed)
        st = lic.check(self.conn, T0)
        self.assertEqual(st.state, lic.REVOKED)
        self.assertTrue(st.ended and st.usable and not st.ok)
        self.assertIn("開發者已經停止更新維護該系統", st.message)
        people.create_student(self.conn, self.staff, "新生", now=T0)        # 全部功能照常
        self.assertFalse(guard.status(self.conn, T0).read_only_for(self.staff))
        self.assertEqual(guard.status(self.conn, T0).reasons(), [])
        summ = [r["summary"] for r in audit.monthly_summary(self.conn, 2026, 12)]
        self.assertIn("開發者已經停止更新維護該系統（本軟體仍可正常使用）", summ)

    def test_unrevoke_with_newer_list(self):
        set_revoked(self.reg, self.lid, True)
        lic.apply_revocation_list(self.conn, self.crl(T0), now=T0)
        set_revoked(self.reg, self.lid, False)
        lic.apply_revocation_list(self.conn, self.crl(T0 + timedelta(hours=1)), now=T0 + timedelta(hours=1))
        self.assertTrue(lic.check(self.conn, T0 + timedelta(hours=1)).ok)

    def test_older_list_cannot_replace_newer(self):
        set_revoked(self.reg, self.lid, True)
        newer = self.crl(T0)
        set_revoked(self.reg, self.lid, False)
        older = self.crl(T0 - timedelta(days=2))
        lic.apply_revocation_list(self.conn, newer, now=T0)
        changed, msg = lic.apply_revocation_list(self.conn, older, now=T0)
        self.assertFalse(changed)
        self.assertIn("更舊", msg)
        self.assertEqual(lic.check(self.conn, T0).state, lic.REVOKED)

    def test_forged_or_wrong_type_lists_rejected(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        forged = sign(Ed25519PrivateKey.generate(),
                      {"type": "revocation_list", "issued_at": "2026-12-01 10:00:00", "revoked": [self.lid]})
        self.assertFalse(lic.apply_revocation_list(self.conn, forged, now=T0)[0])
        license_blob = get_setting(self.conn, "license_blob")
        self.assertFalse(lic.apply_revocation_list(self.conn, license_blob, now=T0)[0])
        with self.assertRaises(ValidationError):   # 撤銷清單不能當授權匯入
            lic.import_license(self.conn, self.admin, self.crl(T0), now=T0)
        self.assertTrue(lic.check(self.conn, T0).ok)
        self.assertTrue(get_setting(self.conn, "crl_last_error"))

    def test_list_time_detects_clock_rollback(self):
        lic.apply_revocation_list(self.conn, self.crl(T0 + timedelta(days=5)), now=T0)
        self.assertEqual(lic.check(self.conn, T0).state, lic.CLOCK_ROLLBACK)

    def test_revoked_license_importable_but_other_machine_not(self):      # 契約第四條第五項（v0.8）
        set_revoked(self.reg, self.lid, True)
        lic.apply_revocation_list(self.conn, self.crl(T0), now=T0)
        blob2, p2 = issue_license(self.key, self.reg, "測試教室", "2027-12-31", now=T0)
        set_revoked(self.reg, p2["license_id"], True)
        lic.apply_revocation_list(self.conn, self.crl(T0 + timedelta(minutes=1)), now=T0 + timedelta(minutes=1))
        lic.import_license(self.conn, self.admin, blob2, now=T0 + timedelta(minutes=1))   # 停止維護的授權仍有效
        self.assertTrue(lic.check(self.conn, T0 + timedelta(minutes=1)).ended)
        blob3, _ = issue_license(self.key, self.reg, "測試教室", "2027-12-31", machine="other-machine", now=T0)
        with self.assertRaises(ValidationError):
            lic.import_license(self.conn, self.admin, blob3, now=T0 + timedelta(minutes=1), this_machine="this")
        blob4, _ = issue_license(self.key, self.reg, "測試教室", "2027-12-31", machine="this", now=T0)
        lic.import_license(self.conn, self.admin, blob4, now=T0 + timedelta(minutes=1), this_machine="this")

    def test_expiry_warning(self):
        st = lic.check(self.conn, T0)
        self.assertIsNone(st.warning(T0.date()))
        later = datetime(2027, 12, 5, 9, 0)
        st = lic.check(self.conn, later)
        self.assertTrue(st.ok)
        self.assertIn("剩 26 天", st.warning(later.date()))


class TestNetworkIsolation(unittest.TestCase):
    NET = re.compile(r"^\s*(import|from)\s+(socket|urllib|http|requests|ftplib|smtplib|PySide6\.QtNetwork)\b", re.M)

    def test_only_the_revocation_fetcher_and_update_checker_use_network(self):
        files = list((ROOT / "scs").rglob("*.py")) + list((ROOT / "ui").rglob("*.py")) + [ROOT / "app.py"]
        hits = sorted(p.relative_to(ROOT).as_posix() for p in files if self.NET.search(p.read_text(encoding="utf-8")))
        self.assertEqual(hits, ["ui/crl_fetcher.py", "ui/update_checker.py"])

    def test_fetcher_only_downloads(self):
        for name in ("crl_fetcher.py", "update_checker.py"):
            src = (ROOT / "ui" / name).read_text(encoding="utf-8")
            for bad in (".post(", ".put(", "sendCustomRequest", ".deleteResource(", "setRawHeader", "QUrlQuery",
                        ".setQuery(", "QHttpMultiPart"):
                self.assertNotIn(bad, src, name)
            self.assertIn("self.nam.get(", src)

    def test_network_urls_only_come_from_fixed_constants(self):          # 審查 S3：網址不能由使用者輸入組成
        import scs.update_feed as uf
        crl = (ROOT / "ui" / "crl_fetcher.py").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"QUrl\(([^)]*)\)", crl), ["url"])                 # 只在 _request() 裡
        self.assertIn("self.url = lic.revocation_url()", crl)
        self.assertIn("self.bundle_url = lic.license_bundle_url()", crl)
        self.assertEqual(re.findall(r"(?<!def )_request\(([^)]+)\)", crl), ["url"])
        self.assertIn('urls = {"crl": self.url, "bundle": self.bundle_url}', crl)
        upd = (ROOT / "ui" / "update_checker.py").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"QUrl\(([^)]*)\)", upd), ["url"])               # 只在 _request() 裡
        self.assertEqual(sorted(re.findall(r"(?<!def )_request\(([^,]+),", upd)), ['feed["package"]["url"]', "self.url"])
        self.assertIn("self.url = url or update_feed.FEED_URL", upd)
        self.assertTrue(uf.FEED_URL.startswith("https://github.com/"))
        self.assertTrue(uf.ALLOWED_PREFIX.startswith("https://github.com/"))


if __name__ == "__main__":
    unittest.main()


class TestPerpetualLicense(Base):
    """預設授權不限期：只有開發端主動撤銷才會失效。"""

    def test_perpetual_valid_until_revoked(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        reg = Registry(pathlib.Path(tmp.name) / "r.json")
        blob, p = issue_license(self.key, reg, "測試教室", now=T0)
        self.assertIsNone(p["expires_on"])
        lic.import_license(self.conn, self.admin, blob, now=T0)
        far = datetime(2040, 1, 1, 9, 0)
        st = lic.check(self.conn, far)
        self.assertTrue(st.ok)
        self.assertIsNone(st.warning(far.date()))
        self.assertIn("不限期", st.message)
        people.create_student(self.conn, self.staff, "十年後的學生", now=far)
        set_revoked(reg, p["license_id"], True, "合約終止")
        lic.apply_revocation_list(self.conn, build_crl(self.key, reg, now=far)[0], now=far)
        self.assertEqual(lic.check(self.conn, far).state, lic.REVOKED)
