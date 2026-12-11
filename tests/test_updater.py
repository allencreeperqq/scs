"""程式更新包：簽章、雜湊、版本、執行環境檢查；啟動器挑版本與退回安裝版。"""
import base64
import importlib.util
import json
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scs import updater

ROOT = Path(__file__).resolve().parent.parent


def pub_of(key):
    raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(raw).decode()


class UpdaterBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.key = Ed25519PrivateKey.generate()
        self.pub = pub_of(self.key)
        # 「安裝版」程式碼：複製一份並改用測試金鑰、版本 1.0.0
        self.bundled = self.tmp / "bundled"
        self.make_code(self.bundled, "1.0.0")
        self.data = self.tmp / "data"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make_code(self, dest, version, marker=""):
        for top in ("scs", "ui"):
            shutil.copytree(ROOT / top, dest / top, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        shutil.copy2(ROOT / "app.py", dest / "app.py")
        init = dest / "scs" / "__init__.py"
        text = init.read_text(encoding="utf-8")
        import re
        text = re.sub(r'__version__ = "[^"]+"', f'__version__ = "{version}"', text) + marker
        init.write_text(text, encoding="utf-8")
        (dest / "scs" / "license_key.py").write_text(f'PUBLIC_KEY_B64 = "{self.pub}"\nREVOCATION_URL = ""\n',
                                                     encoding="utf-8")
        return dest

    def package(self, version, min_runtime=1, key=None, marker=""):
        src = self.make_code(self.tmp / f"src-{version}-{min_runtime}", version, marker)
        out = self.tmp / f"DreamON-Update-{version}.scsupd"
        updater.build_package(src, out, key or self.key, min_runtime, notes=f"版本 {version}")
        return out


class TestPackage(UpdaterBase):
    def test_build_verify_apply(self):
        pkg = self.package("1.1.0")
        m = updater.verify_package(pkg, self.pub, "1.0.0", 1)
        self.assertEqual(m["version"], "1.1.0")
        self.assertTrue(all(not n.startswith(("tools/", "tests/")) for n in m["files"]))
        updater.apply_package(pkg, self.data, self.pub, "1.0.0", 1)
        self.assertEqual([v for v, _, ok in updater.installed_updates(self.data, self.pub)], ["1.1.0"])
        self.assertTrue(updater.installed_updates(self.data, self.pub)[0][2])

    def test_rejects_forged_old_or_incompatible(self):
        with self.assertRaisesRegex(updater.UpdateError, "簽章"):
            updater.verify_package(self.package("1.1.0", key=Ed25519PrivateKey.generate()), self.pub, "1.0.0", 1)
        with self.assertRaisesRegex(updater.UpdateError, "沒有比目前"):
            updater.verify_package(self.package("1.0.0"), self.pub, "1.0.0", 1)
        with self.assertRaisesRegex(updater.UpdateError, "新版安裝檔"):
            updater.verify_package(self.package("1.2.0", min_runtime=2), self.pub, "1.0.0", 1)
        bad = self.tmp / "bad.scsupd"
        bad.write_bytes(b"not a zip")
        with self.assertRaisesRegex(updater.UpdateError, "不是更新包"):
            updater.verify_package(bad, self.pub, "1.0.0", 1)

    def test_rejects_tampered_file(self):
        pkg = self.package("1.1.0")
        tampered = self.tmp / "tampered.scsupd"
        with zipfile.ZipFile(pkg) as src, zipfile.ZipFile(tampered, "w") as dst:
            for n in src.namelist():
                data = src.read(n)
                if n == "scs/db.py":
                    data += b"\n# evil\n"
                dst.writestr(n, data)
        with self.assertRaisesRegex(updater.UpdateError, "不符"):
            updater.verify_package(tampered, self.pub, "1.0.0", 1)

    def test_rejects_path_traversal(self):
        evil = self.tmp / "evil.scsupd"
        manifest = {"type": "scs_update", "version": "9.0.0", "min_runtime": 1,
                    "files": {"../outside.py": updater._sha256(b"x"), "app.py": updater._sha256(b"x"),
                              "scs/__init__.py": updater._sha256(b"x"), "scs/license_key.py": updater._sha256(b"x")}}
        mb = json.dumps(manifest).encode()
        with zipfile.ZipFile(evil, "w") as z:
            z.writestr("manifest.json", mb)
            z.writestr("manifest.sig", base64.b64encode(self.key.sign(mb)).decode())
            for n in manifest["files"]:
                z.writestr(n, b"x")
        with self.assertRaisesRegex(updater.UpdateError, "不安全"):
            updater.verify_package(evil, self.pub, "1.0.0", 1)


class TestChooseAndLauncher(UpdaterBase):
    def test_choose_newest_valid_and_fallback(self):
        self.assertEqual(updater.choose_code_dir(self.bundled, self.data, self.pub, 1)[2], "bundled")
        updater.apply_package(self.package("1.1.0"), self.data, self.pub, "1.0.0", 1)
        updater.apply_package(self.package("1.2.0"), self.data, self.pub, "1.1.0", 1)
        d, v, src = updater.choose_code_dir(self.bundled, self.data, self.pub, 1)
        self.assertEqual((v, src), ("1.2.0", "update"))
        (d / "scs" / "db.py").write_text("# 被改過", encoding="utf-8")       # 1.2.0 被竄改 → 改用 1.1.0
        self.assertEqual(updater.choose_code_dir(self.bundled, self.data, self.pub, 1)[1], "1.1.0")
        updater.remove_updates(self.data)
        self.assertEqual(updater.choose_code_dir(self.bundled, self.data, self.pub, 1)[2], "bundled")

    def test_newer_installer_wins_over_older_update(self):
        updater.apply_package(self.package("1.1.0"), self.data, self.pub, "1.0.0", 1)
        newer_install = self.make_code(self.tmp / "bundled2", "2.0.0")
        self.assertEqual(updater.choose_code_dir(newer_install, self.data, self.pub, 1)[2], "bundled")

    def test_launcher_loads_update_and_falls_back_when_broken(self):
        spec = importlib.util.spec_from_file_location("launcher_t", ROOT / "packaging" / "launcher.py")
        launcher = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(launcher)
        upd = launcher.load_updater(self.bundled)
        self.assertEqual(upd.version_of_code(self.bundled), "1.0.0")
        self.assertEqual(upd.public_key_of_code(self.bundled), self.pub)
        # 壞掉的更新（語法錯誤，但簽章正確）→ 啟動器會退回安裝版
        updater.apply_package(self.package("1.1.0", marker="\nthis is not python(\n"), self.data, self.pub, "1.0.0", 1)
        d, v, src = upd.choose_code_dir(self.bundled, self.data, self.pub, launcher.RUNTIME_VERSION)
        self.assertEqual(src, "update")
        import subprocess
        import sys
        probe = (
            "import sys, importlib.util\n"
            f"spec = importlib.util.spec_from_file_location('L', r'{ROOT / 'packaging' / 'launcher.py'}')\n"
            "L = importlib.util.module_from_spec(spec); spec.loader.exec_module(L)\n"
            f"L.bundled_dir = lambda: __import__('pathlib').Path(r'{self.bundled}')\n"
            f"L.data_dir = lambda: __import__('pathlib').Path(r'{self.data}')\n"
            "import types; fake = types.ModuleType('x')\n"
            "orig_import = __builtins__.__import__\n"
            "def main_stub():\n"
            "    sys.scs_runtime = L.RUNTIME_VERSION\n"
            "    b = L.bundled_dir(); upd = L.load_updater(b)\n"
            "    chosen, version, source = upd.choose_code_dir(b, L.data_dir(), upd.public_key_of_code(b), 1)\n"
            "    sys.path.insert(0, str(chosen))\n"
            "    try:\n"
            "        import scs\n"
            "    except SyntaxError:\n"
            "        L.purge_app_modules(); sys.path.remove(str(chosen)); sys.path.insert(0, str(b)); import scs\n"
            "    print(scs.__version__)\n"
            "main_stub()\n")
        out = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, cwd=str(self.tmp))
        self.assertEqual(out.stdout.strip(), "1.0.0", out.stderr)


if __name__ == "__main__":
    unittest.main()


try:
    from PySide6.QtWidgets import QApplication
except ImportError:  # pragma: no cover
    QApplication = None


@unittest.skipIf(QApplication is None, "未安裝 PySide6")
class TestLicensePageUpdate(UpdaterBase):
    """系統管理 → 授權 → 匯入更新包：驗證、備份資料庫、解開、寫稽核紀錄。"""

    def test_import_update_from_license_page(self):
        import os
        import sys
        from unittest import mock
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])
        import scs
        from scs import auth, db
        conn = db.connect(":memory:")
        auth.create_admin(conn, "root", "老闆", "root-pass-1")
        root = auth.login(conn, "root", "root-pass-1")
        from scs import agreement
        agreement.accept(conn, root.user_id)          # 同意目前版本的契約才能更新（契約第九條）
        from ui.admin_page import AdminPage
        page = AdminPage(conn, lambda: root)
        pkg = self.package("9.9.0")
        fake_db = self.tmp / "data" / "scs.db"
        fake_db.parent.mkdir(parents=True, exist_ok=True)
        from types import SimpleNamespace
        import scs.license as lic

        def lic_state(state):
            return mock.patch("ui.update_install.guard.status",
                              return_value=SimpleNamespace(license=lic.LicenseStatus(state)))
        common = (mock.patch.object(sys, "scs_runtime", 1, create=True),
                  mock.patch("scs.license_key.PUBLIC_KEY_B64", self.pub),
                  mock.patch("ui.update_install.updates_home", lambda: self.data),
                  mock.patch.object(AdminPage, "updates_home", staticmethod(lambda: self.data)),
                  mock.patch("ui.history.db_path", lambda c: fake_db),
                  mock.patch("ui.admin_page.QFileDialog.getOpenFileName", return_value=(str(pkg), "")),
                  mock.patch("ui.alerts.confirm_important", return_value=True),
                  mock.patch("ui.alerts.confirm", return_value=False))
        from contextlib import ExitStack
        with ExitStack() as stack:          # 開發者停止更新維護後不能更新（v0.8）
            for cm in common:
                stack.enter_context(cm)
            stack.enter_context(lic_state(lic.REVOKED))
            err = stack.enter_context(mock.patch("ui.alerts.error"))
            page.import_update()
            self.assertIn("停止更新維護該系統", str(err.call_args))
        self.assertEqual(updater.installed_updates(self.data), [])
        with ExitStack() as stack:
            for cm in common:
                stack.enter_context(cm)
            stack.enter_context(lic_state(lic.VALID))
            page.import_update()
        self.assertEqual([v for v, _, _ in updater.installed_updates(self.data)], ["9.9.0"])
        backups = list((fake_db.parent / "backups").glob("*.db"))
        self.assertEqual(len(backups), 1)
        self.assertIn(f"{scs.__version__}_到_9.9.0", backups[0].name)
        self.assertEqual(conn.execute("SELECT summary FROM audit_logs WHERE action = 'app.update'").fetchone()[0],
                         f"程式更新：{scs.__version__} → 9.9.0")
        conn.close()
        del app
