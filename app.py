#!/usr/bin/env python3
"""Student system of Music center（SSMC，音樂教室點名系統）— 啟動程式。

  python app.py                 使用預設資料庫（Windows：%LOCALAPPDATA%\\SCS\\scs.db）
  python app.py --db 路徑.db     指定資料庫
  python app.py --simulate      產生並開啟「模擬資料」（simulation.db，每次開啟都重新產生，不影響正式資料）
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
    from scs import errlog

    def hook(exc_type, exc, tb):
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        errlog.write(log_path, "程式錯誤", text)          # 遮蔽電話／身分證／Email，超過 1 MB 輪替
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


def sim_hint():
    from scs.simulate import SIM_ACCOUNTS
    roles = {"admin": "最高管理員", "manager": "管理員", "staff": "職員"}
    return ("這是模擬資料（1000 位學生、20 位老師，近兩個月的上課紀錄），每次開啟都會重新產生。\n"
            + "\n".join(f"{roles[r]}：帳號 {u}　密碼 {pw}" for u, pw, _, r in SIM_ACCOUNTS))


SIM_HINT = None


def build_simulation(sim_path, real_db):
    """顯示進度並產生模擬資料庫。"""
    global SIM_HINT
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QProgressDialog
    from scs import simulate
    dlg = QProgressDialog("準備模擬資料…", None, 0, 100)
    dlg.setWindowTitle("產生模擬資料")
    dlg.setWindowModality(Qt.ApplicationModal)
    dlg.setMinimumDuration(0)
    dlg.setMinimumWidth(420)
    dlg.show()

    def progress(pct, text):
        dlg.setValue(pct)
        dlg.setLabelText(text)
        QApplication.processEvents()
    simulate.generate(sim_path, progress=progress, license_from=real_db if real_db.exists() else None)
    dlg.close()
    SIM_HINT = sim_hint()
    return True


def main():
    if "--export-month" in sys.argv[1:]:         # 在背景產生月報的子程序（ui/report_job.py），不開視窗
        from ui import report_job
        return report_job.child_main()
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(DEFAULT_DB))
    ap.add_argument("--simulate", action="store_true", help="產生並開啟模擬資料")
    ap.add_argument("--selfcheck", metavar="報告.json", help="執行環境自我檢查（不碰正式資料庫），結果寫成 JSON")
    args, qt_args = ap.parse_known_args()
    if args.selfcheck:
        from ui import selfcheck
        return selfcheck.run(args.selfcheck)
    real_db = Path(args.db)
    if args.simulate:
        args.db = str(real_db.parent / "simulation.db")
    Path(args.db).parent.mkdir(parents=True, exist_ok=True)

    if sys.platform == "win32":   # 工作列顯示本程式圖示，而不是 Python 的
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SCS.AttendanceSystem")
        except (AttributeError, OSError):
            pass
    app = QApplication([sys.argv[0]] + qt_args)
    import scs
    app.setApplicationName(scs.APP_NAME)
    app.setWindowIcon(QIcon(str(ICON_PATH)))
    install_error_handler(Path(args.db).parent / "error.log")
    if args.simulate:
        apply_theme(app)
        if not build_simulation(Path(args.db), real_db):
            return 0
    conn = db.connect(args.db)
    if os.environ.get("SCS_LAUNCH_DEBUG"):
        import scs
        from scs import updater
        print(f"程式版本 {scs.__version__}（{updater.code_source()}）", file=sys.__stderr__ or sys.stdout, flush=True)
    from scs.services.prefs import get_prefs
    apply_theme(app, get_prefs(conn))
    activity = ActivityFilter()
    app.focusWindowChanged.connect(activity.watch)     # 每個視窗（含對話框）取得焦點時掛上，不必過濾整個程式的事件

    from scs import auth
    from ui.agreement_dialog import ensure_accepted
    if not auth.has_admin(conn):
        setup = SetupAdminDialog(conn)
        if setup.exec() != SetupAdminDialog.Accepted:
            return 0
        from ui.rescue_dialog import RescueCodeDialog
        RescueCodeDialog(setup.rescue_code).exec()          # 建立最高管理員時產生的救援碼（只顯示這一次）
        if not ensure_accepted(conn, setup.user_id):       # 再同意授權使用契約
            return 0
        from scs import release_notes
        release_notes.mark_seen(conn, scs.__version__)      # 第一次安裝：不需要看更新說明
    elif not args.simulate:
        from ui.whats_new import show_if_updated
        show_if_updated(conn)                               # 更新後第一次開啟：登入前顯示這次更新了什麼
    login = LoginDialog(conn, "模擬資料" if args.simulate else "登入", SIM_HINT if args.simulate else None)
    if login.exec() != LoginDialog.Accepted:
        return 0
    if not ensure_accepted(conn, login.session.user_id):    # 舊版升級、或契約改版：最高管理員登入時同意
        return 0
    from ui.rescue_dialog import ensure_rescue_code
    ensure_rescue_code(conn, login.session.user_id)          # 舊版升級：最高管理員登入時補發救援碼
    win = MainWindow(conn, login.session, activity)
    if args.simulate:
        win.title_suffix = "【模擬資料｜每次開啟都會重新產生，不影響正式資料】"
        win.refresh_title()
    win.show()
    from ui import shortcuts                                  # 程式更新後，桌面／開始功能表捷徑換成新圖示與新名稱
    shortcuts.fix_in_background(real_db.parent, ICON_PATH.with_suffix(".ico"), scs.APP_NAME,
                                Path(args.db).parent / "error.log")
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
