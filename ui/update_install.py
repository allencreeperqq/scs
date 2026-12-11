"""安裝／回復程式更新包（系統管理的「匯入更新包」與設定頁的「程式更新」共用）。

任何已登入的帳號（職員、管理員、最高管理員）都可以更新或回復：老闆出差時門市也能自己處理。
每次更新、回復都寫入稽核紀錄（誰、從哪個版本到哪個版本、資料庫備份位置），安裝前一定先備份資料庫。

步驟：檢查授權仍在維護期內 → 驗證更新包（開發端簽章、檔案雜湊、版本、執行環境）→ 使用者確認 →
備份資料庫 → 解開到 <資料夾>/code/<版本>/ → 寫稽核紀錄 → 詢問是否重新開啟程式。
"""
from pathlib import Path

from scs import audit, guard, license as lic
from scs.db import transaction
from ui import alerts


def updates_home():
    """更新包解開的位置：和啟動器找的位置一致（預設資料夾）。"""
    from app import DEFAULT_DB
    return Path(DEFAULT_DB).parent


def restart():
    import sys
    from PySide6.QtCore import QProcess
    from PySide6.QtWidgets import QApplication
    QProcess.startDetached(sys.executable, sys.argv[1:])
    QApplication.quit()


def can_install(widget, conn, session):
    """授權檢查（任何已登入的帳號都可以更新）；不行就顯示原因並回傳 False。"""
    from scs import updater
    if session is None:
        alerts.error(widget, "請先登入")
        return False
    st = guard.status(conn).license
    if st.ended:
        alerts.error(widget, f"<span style='color:#c0392b;font-weight:bold;'>{lic.ENDED_NOTICE}</span>"
                             "，不能再安裝程式更新（本軟體仍可正常使用）。", "無法更新")
        return False
    if not st.ok:
        alerts.error(widget, f"{st.message}。\n需要有效的授權才能安裝程式更新。", "無法更新")
        return False
    from scs import agreement
    if not agreement.accepted(conn):
        alerts.error(widget, "最高管理員還沒有同意目前版本的軟體授權使用契約（契約第九條）。\n"
                             "請最高管理員登入並同意後，才能安裝程式更新。", "無法更新")
        return False
    if updater.runtime_version() is None:
        alerts.error(widget, "目前是開發模式（直接執行原始碼），請在安裝版裡更新。")
        return False
    return True


def install(widget, conn, session, path):
    """驗證並安裝更新包。成功回傳 True（並詢問是否重新開啟）。呼叫前請先 can_install()。"""
    import scs
    from scs import updater
    from scs.license_key import PUBLIC_KEY_B64
    import io
    from scs.update_feed import MAX_PACKAGE_BYTES
    rt = updater.runtime_version()
    try:
        # 讀進記憶體一次：確認視窗顯示的內容和實際安裝的一定是同一份（檔案中途被換掉也沒用）
        if Path(path).stat().st_size > MAX_PACKAGE_BYTES:
            raise updater.UpdateError("更新包太大")
        package = io.BytesIO(Path(path).read_bytes())
        m = updater.verify_package(package, PUBLIC_KEY_B64, scs.__version__, rt)
    except OSError as e:
        alerts.error(widget, f"無法讀取更新包：{e}", "無法使用這個更新包")
        return False
    except updater.UpdateError as e:
        alerts.error(widget, e, "無法使用這個更新包")
        return False
    if not alerts.confirm_important(widget, "程式更新", f"從 {scs.__version__} 更新到 {m['version']}？",
                                    f"發布時間：{m.get('created_at', '')}\n{m.get('notes') or ''}\n\n"
                                    "更新前會先備份資料庫，完成後程式會重新開啟。"):
        return False
    from ui.history import db_path
    backup = None
    src_db = db_path(conn)
    if src_db:
        import sqlite3
        from datetime import datetime
        bdir = src_db.parent / "backups"
        bdir.mkdir(parents=True, exist_ok=True)
        backup = bdir / f"{src_db.stem}_更新前_{scs.__version__}_到_{m['version']}_{datetime.now():%Y%m%d-%H%M%S}.db"
        dst = sqlite3.connect(str(backup))
        conn.backup(dst)
        dst.close()
    try:
        updater.apply_package(package, updates_home(), PUBLIC_KEY_B64, scs.__version__, rt)
    except (updater.UpdateError, OSError) as e:
        alerts.error(widget, e, "更新失敗")
        return False
    with transaction(conn):
        audit.log(conn, session.user_id, "app.update",
                  after={"from": scs.__version__, "to": m["version"], "backup": str(backup) if backup else None},
                  summary=f"程式更新：{scs.__version__} → {m['version']}")
    if alerts.confirm(widget, "更新完成", f"已更新到 {m['version']}，需要重新開啟程式才會生效。現在重新開啟？",
                      f"資料庫備份：{backup}" if backup else None):
        restart()
    return True


def rollback(widget, conn, session):
    """移除所有已匯入的更新包，回到安裝時的版本（更新後不穩定時用）。成功回傳 True。"""
    from scs import updater
    if session is None:
        alerts.error(widget, "請先登入")
        return False
    if updater.runtime_version() is None:
        alerts.error(widget, "目前是開發模式，沒有可回復的更新包。")
        return False
    ups = updater.installed_updates(updates_home())
    if not ups:
        alerts.info(widget, "目前沒有匯入任何更新包，已經是安裝時的版本")
        return False
    if not alerts.confirm_important(widget, "回復到安裝時的版本",
                                    "移除所有已匯入的更新包（" + "、".join(v for v, _, _ in ups) + "），回到安裝時的版本？",
                                    "資料庫不會被刪除；若新版本曾升級資料庫結構，舊版本仍可讀取（只新增欄位）。"):
        return False
    from scs import anchor
    anchor.clear_version_floor()                 # 正常的退回：不要觸發「程式被換回舊版」警示
    updater.remove_updates(updates_home())
    with transaction(conn):
        audit.log(conn, session.user_id, "app.rollback",
                  after={"removed": [v for v, _, _ in ups]}, summary="程式回復到安裝時的版本")
    if alerts.confirm(widget, "已移除更新包", "需要重新開啟程式才會生效。現在重新開啟？"):
        restart()
    return True
