"""執行環境自我檢查：SCS.exe --selfcheck 報告.json

建置安裝檔時，GitHub 的 Windows 電腦會用「打包好的」SCS.exe 跑一次，確認門市會用到的功能都能動：
載入所有程式模組、Qt 視窗、繁體中文字型、Windows DPAPI、登錄檔、SQLite、PDF 加密、備份加密、HTTPS 連線。
也可以在門市電腦上執行，用來排查問題（只讀寫暫存資料夾，不碰正式資料庫）。
"""
import json
import os
import sys
import tempfile
import traceback
from pathlib import Path


def run(out_path):
    results = []

    def check(name, fn):
        try:
            detail = fn()
            results.append({"check": name, "ok": True, "detail": str(detail or "")})
        except Exception as e:  # noqa: BLE001
            results.append({"check": name, "ok": False, "detail": f"{type(e).__name__}: {e}",
                            "trace": traceback.format_exc()[-1500:]})

    tmp = Path(tempfile.mkdtemp(prefix="scs-selfcheck-"))

    def imports():
        import pkgutil
        import scs
        import ui
        n = 0
        for pkg in (scs, ui):
            for m in pkgutil.walk_packages(pkg.__path__, pkg.__name__ + "."):
                __import__(m.name)
                n += 1
        import app  # noqa: F401
        return f"{n} 個模組"
    check("載入所有程式模組", imports)

    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([sys.argv[0]])
    check("Qt 視窗平台", lambda: app.platformName())

    def fonts():
        from PySide6.QtGui import QFontDatabase
        fams = set(QFontDatabase.families())
        if sys.platform == "win32":
            need = [f for f in ("Microsoft JhengHei", "Microsoft JhengHei UI", "Consolas") if f not in fams]
            if need:
                raise RuntimeError("缺少字型：" + "、".join(need))
        return f"{len(fams)} 種字型"
    check("繁體中文字型（微軟正黑體）", fonts)

    def dpapi():
        from scs import secretstore
        t = secretstore.protect(b"selfcheck")
        if sys.platform == "win32" and not t.startswith("dpapi:"):
            raise RuntimeError("沒有使用 DPAPI")
        assert secretstore.unprotect(t) == b"selfcheck"
        return t.split(":")[0]
    check("Windows DPAPI 加解密", dpapi)

    def registry():
        from scs import anchor
        anchor._write("selfcheck", {"ok": 1})
        ok = anchor._read("selfcheck") == {"ok": 1}
        anchor._write("selfcheck", None)
        if not ok:
            raise RuntimeError("寫入後讀不回來")
        return "登錄檔" if sys.platform == "win32" and anchor.STORE_FILE is None else "檔案"
    check("稽核錨點儲存（登錄檔）", registry)

    conn_holder = {}

    def database():
        from scs import auth, db
        conn = db.connect(str(tmp / "scs.db"))
        auth.create_admin(conn, "selfcheck", "自我檢查", "selfcheck-pass-1")
        conn_holder["conn"] = conn
        return "SQLite " + __import__("sqlite3").sqlite_version
    check("SQLite 資料庫與帳號", database)

    def pdf():
        from scs import pdfcrypt
        from scs.services import report_lock
        from ui.pdf import html_to_pdf
        path = tmp / "r.pdf"
        html_to_pdf("<h1>報表 自我檢查</h1><p>中文測試</p>", str(path), keys=report_lock.keys(conn_holder["conn"]))
        raw = path.read_bytes()
        if not (pdfcrypt.is_encrypted(raw) and pdfcrypt.check_password(raw, "selfcheck-pass-1")):
            raise RuntimeError("PDF 沒有正確加密")
        return f"{len(raw) // 1024} KB"
    check("PDF 產生與加密", pdf)

    def month_job():
        """打包後的 SCS.exe 能不能再啟動自己、從標準輸入收到工作並產生月報。"""
        from PySide6.QtCore import QEventLoop, QTimer
        from scs import clock, pdfcrypt
        from scs.services import report_lock
        from ui.report_job import MonthJob
        conn, path = conn_holder["conn"], tmp / "month.pdf"
        now = clock.now()
        job = MonthJob(conn, {"year": now.year, "month": now.month, "path": str(path), "generated_by": "自我檢查",
                              "now": clock.ts(now)}, report_lock.keys(conn))
        out, loop = [], QEventLoop()
        job.done.connect(lambda e: (out.append(e), loop.quit()))
        QTimer.singleShot(60_000, loop.quit)
        job.start()
        loop.exec()
        if out != [""]:
            raise RuntimeError(out[0] if out else "逾時")
        if job.fallback:
            raise RuntimeError("子程序沒有成功，改在主程式產生：" + job.fallback)
        if not pdfcrypt.check_password(path.read_bytes(), "selfcheck-pass-1"):
            raise RuntimeError("PDF 沒有正確加密")
        return "另一個程序"
    check("背景產生月報", month_job)

    def backup():
        from scs import backup as bk, backup_crypto
        conn = conn_holder["conn"]
        src = bk.make_backup(conn, tmp / "b")
        enc = backup_crypto.encrypt_file(conn, src, tmp / "b.db.enc")
        out = backup_crypto.decrypt_file(None, enc, tmp / "back.db", "selfcheck-pass-1")
        if out.read_bytes() != src.read_bytes():
            raise RuntimeError("解密後內容不同")
        return "AES-256-GCM"
    check("備份加密與還原", backup)

    def https():
        if os.environ.get("SCS_SELFCHECK_OFFLINE"):
            return "略過（離線）"
        from PySide6.QtCore import QEventLoop, QTimer
        from ui.crl_fetcher import RevocationFetcher
        f = RevocationFetcher(conn_holder["conn"])
        out, loop = [], QEventLoop()
        f.updated.connect(lambda c, m: (out.append(m), loop.quit()))
        QTimer.singleShot(30_000, loop.quit)
        f.fetch_now()
        loop.exec()
        if not out:
            raise RuntimeError("逾時")
        if "無法連線" in out[0] or "簽章不符" in out[0]:
            raise RuntimeError(out[0])
        return out[0]
    check("HTTPS 連線（下載維護狀態清單）", https)

    ok = all(r["ok"] for r in results)
    import scs
    report = {"ok": ok, "version": scs.__version__, "python": sys.version, "platform": sys.platform,
              "runtime": getattr(sys, "scs_runtime", None), "results": results}
    Path(out_path).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    if "conn" in conn_holder:
        conn_holder["conn"].close()
    return 0 if ok else 1
