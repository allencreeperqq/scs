"""程式更新後自動修正桌面與開始功能表的捷徑（v1.1.4，只在 Windows 安裝版執行）。

為什麼需要：捷徑圖示是 SCS.exe 裡的圖示，「設定 → 程式更新」只更新程式碼、不會換掉 SCS.exe，
所以 v1.1.2 的新圖示與 v1.1.1 的新名稱，只靠程式更新的電腦上捷徑仍是舊的（DreamON Class system）。

做法（只用 Windows 內建的 PowerShell 與 WScript.Shell，不連網、不需要系統管理員權限）：
・把目前程式碼裡的 ui/assets/scs.ico 複製到 %LOCALAPPDATA%\\SCS\\icons\\ssmc-<雜湊>.ico
  （檔名跟著圖示內容改變，Windows 的圖示快取就一定會換新）
・桌面與開始功能表裡「目標是這個 SCS.exe」的捷徑：圖示改指向那個檔案；舊名稱的捷徑與資料夾改成新名稱
・通知檔案總管重新整理圖示
做過一次就記在 icons\\applied.txt，圖示或名稱沒變就不再執行；失敗只寫進 error.log，不影響使用。
"""
import hashlib
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

OLD_NAMES = ("DreamON Class system", "音樂教室點名系統")
STAMP = "applied.txt"

PS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$sh = New-Object -ComObject WScript.Shell
$exes = $env:SSMC_EXE -split '\|'; $ico = $env:SSMC_ICO; $new = $env:SSMC_NEW
$olds = $env:SSMC_OLDS -split '\|'
$desk = if ($env:SSMC_DESK) { $env:SSMC_DESK } else { [Environment]::GetFolderPath('Desktop') }
$progs = if ($env:SSMC_PROGS) { $env:SSMC_PROGS } else { [Environment]::GetFolderPath('Programs') }
$newDir = Join-Path $progs $new
foreach ($o in $olds) {
  $od = Join-Path $progs $o
  if ((Test-Path -LiteralPath $od) -and -not (Test-Path -LiteralPath $newDir)) { Rename-Item -LiteralPath $od -NewName $new }
}
$n = 0
foreach ($d in @($desk, $newDir)) {
  if (-not (Test-Path -LiteralPath $d)) { continue }
  foreach ($f in @(Get-ChildItem -LiteralPath $d -Filter *.lnk)) {
    # WScript.Shell 只認系統字碼頁：中文檔名（例如「（模擬資料）」）在非中文系統會存檔失敗，
    # 所以先複製成英數暫存檔名來讀寫，改好再蓋回原檔
    $tmp = Join-Path $d ('ssmc-tmp-' + [guid]::NewGuid().ToString('N') + '.lnk')
    Copy-Item -LiteralPath $f.FullName -Destination $tmp
    try {
      $l = $sh.CreateShortcut($tmp)
      if ($exes -notcontains $l.TargetPath) { continue }
      $l.IconLocation = "$ico,0"
      $l.Save()
      Copy-Item -LiteralPath $tmp -Destination $f.FullName -Force
    } finally { Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue }
    $n++
    foreach ($o in $olds) {
      if ($f.BaseName.StartsWith($o)) {
        $nn = $new + $f.BaseName.Substring($o.Length) + '.lnk'
        if (-not (Test-Path -LiteralPath (Join-Path $d $nn))) { Rename-Item -LiteralPath $f.FullName -NewName $nn }
        break
      }
    }
  }
}
Write-Output $n
"""


def icon_hash(ico):
    return hashlib.sha256(Path(ico).read_bytes()).hexdigest()[:12]


def plan(data_dir, ico, app_name):
    """回傳 (要用的圖示檔路徑, 記號文字)；已經做過（記號相同）回傳 None。"""
    stamp_text = f"{icon_hash(ico)}|{app_name}"
    icons = Path(data_dir) / "icons"
    stamp = icons / STAMP
    if stamp.exists() and stamp.read_text(encoding="utf-8").strip() == stamp_text:
        return None
    return icons / f"ssmc-{icon_hash(ico)}.ico", stamp_text


def prepare_icon(target, ico):
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        shutil.copy2(ico, target)
    for old in target.parent.glob("ssmc-*.ico"):          # 舊圖示檔（捷徑都改指向新的了）
        if old != target:
            try:
                old.unlink()
            except OSError:
                pass


def run_powershell(exe, ico, app_name, extra_env=None):
    """extra_env：SSMC_DESK／SSMC_PROGS 可指定桌面與「程式集」資料夾（自動測試用）。"""
    exes = {str(exe)}
    try:
        exes.add(str(Path(exe).resolve()))       # 短檔名（RUNNER~1）與長檔名都算同一個程式
    except OSError:
        pass
    env = dict(os.environ, SSMC_EXE="|".join(sorted(exes)), SSMC_ICO=str(ico), SSMC_NEW=app_name, SSMC_OLDS="|".join(OLD_NAMES),
               **(extra_env or {}))
    r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                        "-Command", PS_SCRIPT], env=env, capture_output=True, text=True, timeout=60,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout or "").strip()[:500])
    return r.stdout.strip()


def refresh_shell_icons():
    import ctypes
    ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)     # SHCNE_ASSOCCHANGED：重新整理圖示


def fix(data_dir, ico, app_name, exe, runner=run_powershell, refresh=refresh_shell_icons):
    """修正捷徑；回傳改了幾個捷徑（文字），不需要做回傳 None。"""
    p = plan(data_dir, ico, app_name)
    if p is None:
        return None
    target, stamp_text = p
    prepare_icon(target, ico)
    out = runner(exe, target, app_name)
    if refresh:
        refresh()
    (target.parent / STAMP).write_text(stamp_text, encoding="utf-8")
    return out


def fix_in_background(data_dir, ico, app_name, log_path):
    """安裝版（SCS.exe）才做；在背景執行，不拖慢開啟。"""
    if sys.platform != "win32" or not getattr(sys, "frozen", False) or not Path(ico).exists():
        return None

    def work():
        try:
            fix(data_dir, ico, app_name, Path(sys.executable).resolve())
        except Exception as e:  # noqa: BLE001 — 捷徑修不好不影響使用
            from scs import errlog
            errlog.write(log_path, "更新捷徑圖示失敗", f"{type(e).__name__}: {e}")

    t = threading.Thread(target=work, name="fix-shortcuts", daemon=True)
    t.start()
    return t
