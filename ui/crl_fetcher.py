"""下載開發者的維護狀態清單（程式內部稱撤銷清單，需求 7）。

v1.1.0 起授權改用「授權金鑰」，不再從網路取得授權；網路只用來得知開發者是否已停止更新維護。

整個程式只有兩個檔案有網路程式碼：這裡，以及 ui/update_checker.py（檢查／下載程式更新）。
兩者都由 tests/test_license.py 的網路隔離測試把關：
- 只發出 HTTPS GET，網址固定寫在 scs/license_key.py
- 不附帶任何門市資料、帳號、機器碼或查詢參數
- 下載內容必須有開發者簽章才會被採用

頻率：約一天一次（成功後隔 20 小時；失敗時每 5 分鐘的計時器會再試）。
"""
import os
import sqlite3
from datetime import datetime, timedelta

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from scs import clock, license as lic
from scs.db import get_setting

CHECK_EVERY = timedelta(hours=20)     # 成功後隔 20 小時再檢查（約一天一次）
POLL_MS = 5 * 60 * 1000
TIMEOUT_MS = 20_000
MAX_BYTES = 64 * 1024


def _request(url):
    req = QNetworkRequest(QUrl(url))
    req.setHeader(QNetworkRequest.UserAgentHeader, "SCS")
    req.setAttribute(QNetworkRequest.RedirectPolicyAttribute, QNetworkRequest.NoLessSafeRedirectPolicy)
    req.setTransferTimeout(TIMEOUT_MS)
    return req


class RevocationFetcher(QObject):
    updated = Signal(bool, str)   # (是否有變動, 說明)；一次檢查（可能下載兩個檔案）結束後發出一次

    def __init__(self, conn, parent=None):
        super().__init__(parent)
        self.conn = conn
        self.url = lic.revocation_url()
        self.nam = QNetworkAccessManager(self)
        self.reply = None
        self.queue, self.results = [], []
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.maybe_fetch)

    def start(self):
        if not self.url or os.environ.get("SCS_NO_NETWORK"):
            return
        QTimer.singleShot(5_000, self.maybe_fetch)
        self.timer.start(POLL_MS)

    @staticmethod
    def _older_than(ts, delta):
        return not ts or datetime.now() - clock.parse_ts(ts) >= delta

    def due(self):
        return self._older_than(get_setting(self.conn, "crl_last_download"), CHECK_EVERY)

    def maybe_fetch(self):
        try:
            if self.due():
                self.fetch_now()
        except sqlite3.ProgrammingError:      # 資料庫已關閉（程式結束中）
            self.timer.stop()

    def fetch_now(self, kinds=("crl",)):
        if not self.url or self.reply is not None:
            return
        urls = {"crl": self.url}
        self.queue = [(k, urls[k]) for k in kinds if urls.get(k)]
        self.results = []
        self._next()

    def _next(self):
        if not self.queue:
            if self.results:
                self.updated.emit(any(c for c, _ in self.results), "；".join(m for _, m in self.results))
            return
        self.kind, url = self.queue.pop(0)
        self.reply = self.nam.get(_request(url))
        self.reply.finished.connect(self._done)

    def _done(self):
        reply, self.reply = self.reply, None
        try:
            if reply.error() != QNetworkReply.NoError:
                lic.record_fetch_failure(self.conn, reply.errorString())
                self.results.append((False, "無法連線下載維護狀態清單：" + reply.errorString()))
                return
            data = bytes(reply.read(MAX_BYTES + 1))
            if len(data) > MAX_BYTES:
                lic.record_fetch_failure(self.conn, "維護狀態清單檔案過大")
                self.results.append((False, "下載的檔案過大，已忽略"))
                return
            self.results.append(lic.apply_revocation_list(self.conn, data.decode("utf-8", "replace"),
                                                          source="download"))
        except sqlite3.ProgrammingError:
            self.queue = []
        finally:
            reply.deleteLater()
            self._next()
