#!/usr/bin/env python3
"""音樂教室點名系統 — 啟動程式。

  python app.py                 使用預設資料庫（Windows：%LOCALAPPDATA%\\SCS\\scs.db）
  python app.py --db 路徑.db     指定資料庫
"""
import argparse
import os
import sys
from pathlib import Path

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from scs import db
from ui.login import LoginDialog, SetupAdminDialog
from ui.main_window import ActivityFilter, MainWindow
from ui.style import apply_theme

ICON_PATH = Path(__file__).resolve().parent / "ui" / "assets" / "scs.png"

if sys.platform == "win32":   # Windows 11：%LOCALAPPDATA%/SCS/scs.db
    DEFAULT_DB = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "SCS" / "scs.db"
else:
    DEFAULT_DB = Path.home() / ".local" / "share" / "scs" / "scs.db"


def install_error_handler(log_path):
    """未預期的程式錯誤：寫入 error.log 並跳出紅色提示，不再無聲失敗。"""
    import traceback
    from datetime import datetime

    def hook(exc_type, exc, tb):
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        try:
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(f"===== {datetime.now():%Y-%m-%d %H:%M:%S}\n{text}\n")
        except OSError:
            pass
        if sys.__stderr__ is not None:     # Windows 視窗模式（pythonw）沒有 stderr
            sys.__stderr__.write(text)
        try:
            from ui import alerts
            alerts.error(None, f"程式發生未預期的錯誤，這個操作沒有完成。\n"
                               f"錯誤已記錄在：{log_path}\n請把這個檔案提供給開發端。\n\n{exc_type.__name__}: {exc}",
                         "程式錯誤")
        except Exception:
            pass
    sys.excepthook = hook


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(DEFAULT_DB))
    args, qt_args = ap.parse_known_args()
    Path(args.db).parent.mkdir(parents=True, exist_ok=True)

    if sys.platform == "win32":   # 工作列顯示本程式圖示，而不是 Python 的
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SCS.AttendanceSystem")
        except (AttributeError, OSError):
            pass
    app = QApplication([sys.argv[0]] + qt_args)
    app.setApplicationName("音樂教室點名系統")
    app.setWindowIcon(QIcon(str(ICON_PATH)))
    install_error_handler(Path(args.db).parent / "error.log")
    conn = db.connect(args.db)
    from scs.services.prefs import get_prefs
    apply_theme(app, get_prefs(conn))
    activity = ActivityFilter()
    app.installEventFilter(activity)

    from scs import auth
    if not auth.has_admin(conn) and SetupAdminDialog(conn).exec() != SetupAdminDialog.Accepted:
        return 0
    login = LoginDialog(conn)
    if login.exec() != LoginDialog.Accepted:
        return 0
    win = MainWindow(conn, login.session, activity)
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
