"""每月自動匯出總表（月報 PDF）到資料庫旁的 history 資料夾。

・每過完一個月，下次開程式（或程式開著跨月）就會自動產生上個月的總表，例如 history/2026年11月_總表.pdf
・電腦關機好幾個月也會補齊中間每一個月（最多補 24 個月）
・已存在的檔案不覆蓋；匯出紀錄寫在 settings 的 history_last_month
・PDF 用「最高管理員的登入密碼」加密；最高管理員登入過一次之前不匯出（不會留下未加密的總表），之後自動補做
・資料庫若是 simulation.db（模擬資料），則放在 history_simulation，避免和正式資料混在一起
"""
from pathlib import Path

from scs import audit, clock
from scs.db import get_setting, set_setting, transaction

MAX_BACKFILL = 24


def db_path(conn):
    for row in conn.execute("PRAGMA database_list"):
        if row[1] == "main":
            return Path(row[2]) if row[2] else None
    return None


def history_dir(conn):
    p = db_path(conn)
    if p is None:
        return None
    return p.parent / ("history" if p.stem == "scs" else f"history_{p.stem}")


def month_filename(year, month):
    return f"{year}年{month:02d}月_總表.pdf"


def _prev(y, m):
    return (y - 1, 12) if m == 1 else (y, m - 1)


def _next(y, m):
    return (y + 1, 1) if m == 12 else (y, m + 1)


def months_due(conn, today):
    """需要匯出的月份（由舊到新）。第一次使用只匯出上個月。"""
    last = _prev(today.year, today.month)
    done = get_setting(conn, "history_last_month")
    if done:
        y, m = map(int, done.split("-"))
        cur = _next(y, m)
    else:
        cur = last
    out = []
    while cur <= last and len(out) < MAX_BACKFILL:
        out.append(cur)
        cur = _next(*cur)
    return out


def _prepare(conn, year, month, folder, now):
    """回傳 (檔案路徑, 工作內容, 加密金鑰)。"""
    from scs.services import report_lock
    keys = report_lock.keys(conn)
    if not keys:
        raise ValueError("最高管理員還沒有登入過，還不能用最高管理員的密碼加密報表")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / month_filename(year, month)
    return path, {"year": year, "month": month, "path": str(path), "generated_by": "系統自動匯出",
                  "now": clock.ts(now)}, keys


def _log(conn, year, month, path, now):
    with transaction(conn):
        audit.log(conn, None, "report.auto_export", after={"month": f"{year}-{month:02d}", "file": str(path)},
                  summary=f"系統自動匯出 {year} 年 {month} 月總表", now=now)


def export_month(conn, year, month, folder, now=None):
    from ui.report_job import make_pdf
    now = now or clock.now()
    path, req, keys = _prepare(conn, year, month, folder, now)
    if not path.exists():
        make_pdf(conn, req, keys)
        _log(conn, year, month, path, now)
    return path


def can_export(conn):
    from scs.services import report_lock
    return history_dir(conn) is not None and report_lock.is_set(conn)


def start_one(conn, year, month, done, now=None):
    """在背景匯出一個月並記下進度；完成後呼叫 done(錯誤訊息)，成功時是空字串。"""
    from ui.report_job import MonthJob
    now = now or clock.now()
    path, req, keys = _prepare(conn, year, month, history_dir(conn), now)

    def finished(error, made=True):
        if not error:
            if made:
                _log(conn, year, month, path, now)
            set_setting(conn, "history_last_month", f"{year}-{month:02d}")
        done(error)
    if path.exists():
        finished("", made=False)
        return
    job = MonthJob(conn, req, keys)
    job.done.connect(finished)
    job.start()


def export_due(conn, now=None):
    """匯出所有到期的月份，回傳產生（或已存在）的檔案路徑。"""
    now = now or clock.now()
    from scs.services import report_lock
    folder = history_dir(conn)
    if folder is None or not report_lock.is_set(conn):
        return []
    paths = []
    for y, m in months_due(conn, now.date()):
        paths.append(export_month(conn, y, m, folder, now))
        set_setting(conn, "history_last_month", f"{y}-{m:02d}")
    return paths
