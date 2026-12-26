"""資料庫備份與還原。

・每天第一次開程式（或程式開著跨日）自動備份到資料庫旁的 backups/daily/，保留最近 N 份（預設 30）
・可設定「第二個備份位置」（隨身碟、外接硬碟、NAS），每次也複製一份過去——v1.0 起是加密檔（*.db.enc，見 backup_crypto）
・使用 SQLite 的 backup API：程式開著（WAL 模式）也能安全備份
・還原：先把目前的資料庫備份一份「還原前」，再把備份內容整份寫回（需最高管理員＋密碼，留下稽核紀錄）
"""
import shutil
import sqlite3
from pathlib import Path

from . import clock
from .db import get_setting, set_setting

PREFIX_DAILY = "每日"
PREFIX_MANUAL = "手動"
PREFIX_BEFORE_RESTORE = "還原前"


def db_path(conn):
    for row in conn.execute("PRAGMA database_list"):
        if row[1] == "main":
            return Path(row[2]) if row[2] else None
    return None


def backup_root(conn):
    p = db_path(conn)
    if p is None:
        return None
    return p.parent / ("backups" if p.stem == "scs" else f"backups_{p.stem}")


def daily_dir(conn):
    root = backup_root(conn)
    return root / "daily" if root else None


def make_backup(conn, dest_dir, prefix=PREFIX_MANUAL, now=None):
    """備份目前的資料庫到 dest_dir，回傳檔案路徑。先寫暫存檔、檢查完整性再改名，不會留下壞掉的備份。"""
    now = now or clock.now()
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    stem = (db_path(conn) or Path("scs")).stem
    final = dest_dir / f"{stem}_{prefix}_{now:%Y%m%d-%H%M%S}.db"
    tmp = final.with_suffix(".tmp")
    dst = sqlite3.connect(str(tmp))
    try:
        conn.backup(dst)
        ok = dst.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        dst.close()
    if ok != "ok":
        tmp.unlink(missing_ok=True)
        raise OSError(f"備份檔完整性檢查失敗：{ok}")
    tmp.replace(final)
    return final


def rotate(dest_dir, keep, prefix=PREFIX_DAILY):
    """只保留最近 keep 份（只動指定前綴的備份檔）。"""
    d = Path(dest_dir)
    files = sorted(list(d.glob(f"*_{prefix}_*.db")) + list(d.glob(f"*_{prefix}_*.db.enc")),
                   key=lambda p: p.name, reverse=True)
    for f in files[keep:]:
        f.unlink(missing_ok=True)
    return len(files[keep:])


def daily_due(conn, now=None):
    now = now or clock.now()
    last = get_setting(conn, "backup_last_at")
    return daily_dir(conn) is not None and (not last or last[:10] < now.date().isoformat())


EXTRA_DIRNAME = "SSMC備份"              # 第二備份位置（隨身碟等）裡的資料夾
LEGACY_EXTRA_DIRNAME = "DreamON備份"    # v1.1.0 以前的名稱：還原時仍會列出


LOW_SPACE_FACTOR = 5       # 剩餘空間不到「再做 5 份備份」就提醒


def _mb(n):
    return f"{n / 1024 / 1024:,.0f} MB" if n < 1024 ** 3 else f"{n / 1024 ** 3:,.1f} GB"


def backup_size(conn):
    """一份備份大約多大（資料庫＋WAL）。"""
    p = db_path(conn)
    if p is None:
        return 0
    return sum(f.stat().st_size for f in (p, p.with_name(p.name + "-wal")) if f.exists())


def check_space(folder, need, what="硬碟"):
    """備份前檢查剩餘空間（v1.1.4）。空間不夠做一份就丟出 OSError；偏低回傳提醒文字，足夠回傳 None。"""
    folder = Path(folder)
    probe = folder
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    free = shutil.disk_usage(probe).free
    if free < need * 2:
        raise OSError(f"{what}剩餘空間不足（剩 {_mb(free)}，備份需要約 {_mb(need * 2)}），"
                      "請清理空間或換一個備份位置")
    if free < need * LOW_SPACE_FACTOR:
        return f"{what}剩餘空間偏低（剩 {_mb(free)}，大約只夠再備份 {free // max(need, 1)} 份），請盡快清理"
    return None


def run_daily(conn, keep=30, extra_dir="", now=None):
    """每日自動備份；回傳 (主要備份檔, 第二位置錯誤訊息或 None)。"""
    now = now or clock.now()
    return finish_daily(conn, *make_daily(conn, keep, extra_dir, now), now)


def make_daily(conn, keep, extra_dir, now):
    """每日備份的檔案工作，不寫資料庫，可以在背景執行緒用唯讀連線做。保留份數不變（R10），只在備份前檢查空間。

    回傳 (主要備份檔, 警告或 None)，要再交給 finish_daily() 記錄結果。
    """
    need = backup_size(conn)
    low = check_space(daily_dir(conn), need, "電腦硬碟")
    path = make_backup(conn, daily_dir(conn), PREFIX_DAILY, now)
    rotate(daily_dir(conn), keep)
    extra_error = None
    if extra_dir:
        from . import backup_crypto
        try:
            target = Path(extra_dir) / EXTRA_DIRNAME
            target.mkdir(parents=True, exist_ok=True)
            low = check_space(target, need, "第二個備份位置") or low
            if backup_crypto.can_encrypt(conn):        # 隨身碟最容易遺失：放加密檔（審查 S4）
                backup_crypto.encrypt_file(conn, path, target / (path.name + backup_crypto.SUFFIX))
            else:
                shutil.copy2(path, target / path.name)
                extra_error = "第二個備份位置的備份還沒有加密：請最高管理員登入一次，之後的備份就會加密"
            rotate(target, keep)
        except OSError as e:
            extra_error = f"第二個備份位置無法寫入（{extra_dir}）：{e}"
    return path, extra_error or low


def finish_daily(conn, path, extra_error, now):
    set_setting(conn, "backup_last_at", clock.ts(now))
    set_setting(conn, "backup_last_file", str(path))
    set_setting(conn, "backup_last_error", extra_error or "")
    return path, extra_error


def status(conn, now=None):
    now = now or clock.now()
    last = get_setting(conn, "backup_last_at")
    days = (now - clock.parse_ts(last)).days if last else None
    return {"last_at": last, "last_file": get_setting(conn, "backup_last_file"),
            "error": get_setting(conn, "backup_last_error") or None, "days_since": days,
            "stale": days is None or days >= 2}


def list_backups(conn, extra_dir=""):
    """所有備份檔（每日、手動、還原前、更新前），新的在前：[(路徑, 大小 bytes)]。"""
    root = backup_root(conn)
    files = []
    if root and root.exists():
        files += [p for p in root.rglob("*.db") if p.is_file()]
    for name in (EXTRA_DIRNAME, LEGACY_EXTRA_DIRNAME) if extra_dir else ():
        d = Path(extra_dir) / name
        if d.exists():
            files += list(d.glob("*.db")) + list(d.glob("*.db.enc"))
    files = sorted(set(files), key=lambda p: p.stat().st_mtime, reverse=True)
    return [(p, p.stat().st_size) for p in files]


def inspect_backup(path):
    """檢查備份檔可用：完整性、資料庫版本、學生數、最後一筆紀錄時間。"""
    src = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)
    try:
        ok = src.execute("PRAGMA integrity_check").fetchone()[0]
        if ok != "ok":
            raise OSError(f"備份檔已損毀：{ok}")
        version = src.execute("SELECT version FROM schema_version").fetchone()[0]
        students = src.execute("SELECT COUNT(*) FROM students").fetchone()[0]
        last = src.execute("SELECT MAX(ts) FROM audit_logs").fetchone()[0]
        return {"schema_version": version, "students": students, "last_activity": last}
    except sqlite3.DatabaseError as e:
        raise OSError(f"這不是本系統的備份檔：{e}")
    finally:
        src.close()


def restore(conn, path, now=None):
    """把備份整份寫回目前的資料庫。回傳「還原前」安全備份的路徑。呼叫端需要重新開啟程式。"""
    info = inspect_backup(path)
    safety = make_backup(conn, backup_root(conn) / "before_restore", PREFIX_BEFORE_RESTORE, now)
    src = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)
    try:
        src.backup(conn)
    finally:
        src.close()
    return safety, info
