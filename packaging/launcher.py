"""SCS.exe 的啟動器（只在安裝版使用）。

安裝版分兩層：這個啟動器＋Python／Qt 等套件（執行環境）是固定的；程式碼（scs、ui、app.py）放在
_internal/code/。啟動時會檢查資料夾裡有沒有已匯入、簽章正確、版本更新的「更新包」程式碼
（%LOCALAPPDATA%\\SCS\\code\\<版本>\\），有就用它，否則用安裝時附的程式碼。

RUNTIME_VERSION：執行環境版本。只有更換 Python／Qt／套件（需要重新安裝）時才加 1；
更新包的 min_runtime 大於它時不會被使用。
"""
import importlib.util
import os
import sys
import traceback
from datetime import datetime
from pathlib import Path

RUNTIME_VERSION = 2          # 2：v1.0（加入 AES-GCM、DPAPI 用的 ctypes.wintypes、secrets 等模組）


def data_dir():
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "SCS"
    return Path.home() / ".local" / "share" / "scs"


def bundled_dir():
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)) / "code"
    return Path(__file__).resolve().parent.parent


def log(msg):
    try:
        d = data_dir()
        d.mkdir(parents=True, exist_ok=True)
        f = d / "error.log"
        if f.exists() and f.stat().st_size > 1024 * 1024:      # 超過 1 MB 輪替
            f.replace(d / "error.log.1")
        with open(f, "a", encoding="utf-8") as f:
            f.write(f"===== {datetime.now():%Y-%m-%d %H:%M:%S} 啟動器\n{msg}\n")
    except OSError:
        pass
    if os.environ.get("SCS_LAUNCH_DEBUG") and sys.__stderr__:
        sys.__stderr__.write(msg + "\n")


def load_updater(code_dir):
    spec = importlib.util.spec_from_file_location("_scs_boot_updater", Path(code_dir) / "scs" / "updater.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def purge_app_modules():
    for name in list(sys.modules):
        if name == "app" or name.split(".")[0] in ("scs", "ui"):
            del sys.modules[name]


def main():
    sys.scs_runtime = RUNTIME_VERSION
    bundled = bundled_dir()
    chosen, version, source = bundled, "?", "bundled"
    try:
        upd = load_updater(bundled)
        version = upd.version_of_code(bundled)
        chosen, version, source = upd.choose_code_dir(bundled, data_dir(), upd.public_key_of_code(bundled),
                                                      RUNTIME_VERSION)
    except Exception:  # noqa: BLE001 — 挑選失敗就用安裝版
        log("挑選程式版本失敗，改用安裝版：\n" + traceback.format_exc())
    if os.environ.get("SCS_LAUNCH_DEBUG"):
        log(f"使用程式碼：{chosen}（{source} {version}）")
    sys.scs_code_source, sys.scs_code_dir = source, str(chosen)
    sys.path.insert(0, str(chosen))
    try:
        import app
    except Exception:  # noqa: BLE001
        if source != "update":
            raise
        log(f"更新包 {version} 無法載入，改用安裝版：\n" + traceback.format_exc())
        purge_app_modules()
        sys.path.remove(str(chosen))
        sys.path.insert(0, str(bundled))
        sys.scs_code_source, sys.scs_code_dir = "bundled", str(bundled)
        import app
    return app.main()


if __name__ == "__main__":
    sys.exit(main())
