"""v1.1.4：程式更新後自動修正桌面／開始功能表捷徑（圖示與舊名稱）。PowerShell 部分以假的 runner 代替。"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from ui import shortcuts


class TestShortcutFix(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.ico = self.tmp / "scs.ico"
        self.ico.write_bytes(b"icon-v1")
        self.calls = []

    def runner(self, exe, ico, name):
        self.calls.append((exe, ico, name))
        return "2"

    def fix(self, name="Student system of Music center"):
        return shortcuts.fix(self.tmp / "data", self.ico, name, Path("C:/SCS.exe"), runner=self.runner, refresh=None)

    def test_runs_once_per_icon_and_name(self):
        self.assertEqual(self.fix(), "2")
        exe, ico, name = self.calls[0]
        self.assertTrue(ico.exists() and ico.read_bytes() == b"icon-v1")
        self.assertIn(shortcuts.icon_hash(self.ico), ico.name)               # 檔名跟著內容變：圖示快取一定換新
        self.assertIsNone(self.fix())                                         # 沒變就不再執行
        self.assertEqual(len(self.calls), 1)
        self.ico.write_bytes(b"icon-v2")                                      # 換圖示 → 再做一次，舊圖示檔刪掉
        self.fix()
        self.assertEqual(len(self.calls), 2)
        self.assertEqual([p.name for p in (self.tmp / "data" / "icons").glob("ssmc-*.ico")], [self.calls[1][1].name])
        self.fix(name="新名稱")                                               # 改名 → 也再做一次
        self.assertEqual(len(self.calls), 3)

    def test_failure_does_not_stamp(self):
        def boom(*_):
            raise RuntimeError("powershell 失敗")
        with self.assertRaises(RuntimeError):
            shortcuts.fix(self.tmp / "data", self.ico, "X", Path("C:/SCS.exe"), runner=boom, refresh=None)
        self.assertEqual(self.fix(name="X"), "2")                             # 下次開啟會再試

    def test_script_covers_old_names_and_only_our_exe(self):
        self.assertIn("DreamON Class system", shortcuts.OLD_NAMES)
        self.assertIn("$exes -notcontains $l.TargetPath", shortcuts.PS_SCRIPT)   # 只動目標是這個 SCS.exe 的捷徑
        self.assertIn("IconLocation", shortcuts.PS_SCRIPT)

    def test_not_frozen_does_nothing(self):
        self.assertIsNone(shortcuts.fix_in_background(self.tmp, self.ico, "X", self.tmp / "e.log"))


@unittest.skipUnless(sys.platform == "win32", "只在 Windows（CI）實際執行 PowerShell")
class TestShortcutFixWindows(unittest.TestCase):
    def make_lnk(self, path, target, args=""):
        ps = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:L); $s.TargetPath=$env:T; "
              "$s.Arguments=$env:A; $s.Save()")
        subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps], check=True,
                       env=dict(os.environ, L=str(path.with_name("mk-tmp.lnk")), T=str(target), A=args))
        os.replace(path.with_name("mk-tmp.lnk"), path)          # WScript.Shell 不能直接存中文檔名（英文系統）

    def read_lnk(self, path):
        tmp = path.with_name("rd-tmp.lnk")
        shutil.copyfile(path, tmp)
        self.addCleanup(lambda: tmp.exists() and tmp.unlink())
        ps = "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:L); $s.IconLocation"
        return subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps], check=True, capture_output=True,
                              text=True, env=dict(os.environ, L=str(tmp))).stdout.strip()

    def test_real_shortcuts(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        exe, other = tmp / "SCS.exe", tmp / "Other.exe"
        exe.write_bytes(b"x")
        other.write_bytes(b"x")
        ico = tmp / "ssmc-test.ico"
        ico.write_bytes(b"x")
        desk, progs = tmp / "Desktop", tmp / "Programs"
        (progs / "DreamON Class system").mkdir(parents=True)
        desk.mkdir()
        self.make_lnk(desk / "DreamON Class system.lnk", exe)
        self.make_lnk(desk / "DreamON Class system（模擬資料）.lnk", exe, "--simulate")
        self.make_lnk(desk / "別的程式.lnk", other)
        self.make_lnk(progs / "DreamON Class system" / "DreamON Class system.lnk", exe)
        new = "Student system of Music center"
        out = shortcuts.run_powershell(exe, ico, new, {"SSMC_DESK": str(desk), "SSMC_PROGS": str(progs)})
        self.assertEqual(out.splitlines()[-1], "3")
        self.assertTrue((desk / f"{new}.lnk").exists())
        self.assertTrue((desk / f"{new}（模擬資料）.lnk").exists())
        self.assertFalse((desk / "DreamON Class system.lnk").exists())
        self.assertTrue((progs / new / f"{new}.lnk").exists())
        self.assertIn("ssmc-test.ico", self.read_lnk(desk / f"{new}.lnk"))
        self.assertNotIn("ssmc-test.ico", self.read_lnk(desk / "別的程式.lnk"))      # 別的程式的捷徑不動
        self.assertEqual(sorted(p.name for p in desk.iterdir() if p.name.startswith("ssmc-tmp")), [])  # 暫存檔有清掉


if __name__ == "__main__":
    unittest.main()
