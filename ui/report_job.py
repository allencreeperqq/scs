"""在另一個程序產生月報 PDF，畫面不會停住（v1.1.9）。

主程式啟動自己並加上 --export-month，要做的事與加密金鑰從標準輸入傳過去（不放在命令列，其他程式看不到）。
子程序只用唯讀方式開啟資料庫，寫完暫存檔才改成正式檔名；稽核紀錄由主程式寫。
子程序開不起來或中途失敗時，改在主程式裡做（畫面會停幾秒，但報表照樣產生）。
"""
import json
import os
import sqlite3
import sys
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QTimer, Signal

from scs import __version__, clock

FLAG = "--export-month"
TIMEOUT_MS = 5 * 60 * 1000


def make_pdf(conn, req, keys):
    """產生月報 PDF。req：year、month、path，以及 monthly_report／monthly_parts 的篩選條件。"""
    from scs.reports import data, render
    from ui.pdf import report_to_pdf
    rep = data.monthly_report(conn, req["year"], req["month"], teacher_id=req.get("teacher_id"),
                              student_id=req.get("student_id"), generated_by=req["generated_by"],
                              now=clock.parse_ts(req["now"]), student_scope=req.get("student_scope", "lessons"))
    parts = render.monthly_parts(rep, req.get("title_filter", ""), req.get("sections"))
    tmp = Path(req["path"] + ".tmp")
    try:
        report_to_pdf(parts, tmp, landscape=True, keys=keys)
        os.replace(tmp, req["path"])
    finally:
        tmp.unlink(missing_ok=True)


# ---------- 子程序 ----------

def _stdin_bytes():
    if sys.stdin is not None:
        return sys.stdin.buffer.read()
    import ctypes                       # Windows 視窗程式沒有 sys.stdin，但主程式接上的管線還在
    import msvcrt
    get = ctypes.windll.kernel32.GetStdHandle
    get.restype = ctypes.c_void_p
    with os.fdopen(msvcrt.open_osfhandle(get(-10), os.O_RDONLY), "rb") as f:
        return f.read()


def open_readonly(path):
    conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def child_main():
    """任何錯誤都只用結束代碼回報：打包後的視窗程式若有未處理的錯誤，會跳出嚇人的系統視窗。"""
    try:
        return _child()
    except Exception:  # noqa: BLE001
        import traceback
        if sys.stderr is not None:
            traceback.print_exc()
        return 1


def _child():
    req = json.loads(_stdin_bytes().decode("utf-8"))
    if req["version"] != __version__:       # 主程式開著時匯入了更新：交回主程式自己做
        return 3
    from PySide6.QtGui import QGuiApplication
    app = QGuiApplication([sys.argv[0]])
    conn = open_readonly(req["db"])
    try:
        make_pdf(conn, req, {k: bytes.fromhex(v) for k, v in req["keys"].items()})
    finally:
        conn.close()
    del app
    return 0


# ---------- 主程式 ----------

def command():
    if getattr(sys, "frozen", False):
        return sys.executable, [FLAG]
    return sys.executable, [str(Path(__file__).resolve().parent.parent / "app.py"), FLAG]


class MonthJob(QObject):
    """產生一份月報。done(錯誤訊息)：成功時是空字串。"""
    done = Signal(str)
    _alive = set()              # 換頁或交班時不會被回收，做到完成為止

    def __init__(self, conn, req, keys):
        super().__init__()
        self.conn, self.req, self.keys = conn, req, keys
        self.fallback = ""      # 改在主程式裡做的原因
        self.finished = False
        self.proc = None

    def start(self):
        from scs.backup import db_path
        MonthJob._alive.add(self)
        db = db_path(self.conn)
        if db is None:                                      # 暫存資料庫：別的程序打不開
            QTimer.singleShot(0, lambda: self.run_here("暫存資料庫"))
            return
        self.proc = QProcess(self)
        self.proc.finished.connect(lambda code, status: self.ended(code, status))
        self.proc.errorOccurred.connect(
            lambda e: self.run_here("無法啟動") if e == QProcess.FailedToStart else None)
        self.proc.setStandardOutputFile(QProcess.nullDevice())
        QTimer.singleShot(TIMEOUT_MS, self.proc, self.proc.kill)
        exe, args = command()
        self.proc.start(exe, args)
        self.proc.write(json.dumps(dict(self.req, db=str(db), version=__version__,
                                        keys={k: v.hex() for k, v in self.keys.items()})).encode("utf-8"))
        self.proc.closeWriteChannel()

    def ended(self, code, status):
        if status == QProcess.NormalExit and code == 0:
            self.finish("")
        else:
            err = bytes(self.proc.readAllStandardError()).decode("utf-8", "replace")[-1500:]
            self.run_here(f"結束代碼 {code}\n{err}")

    def run_here(self, why):
        if self.finished:
            return
        self.fallback = why
        try:
            make_pdf(self.conn, self.req, self.keys)
        except (OSError, ValueError, sqlite3.Error) as e:
            self.finish(str(e) or type(e).__name__)
            return
        self.finish("")

    def finish(self, error):
        if self.finished:
            return
        self.finished = True
        MonthJob._alive.discard(self)
        self.done.emit(error)
        self.deleteLater()
