"""下載開發者的維護狀態清單（程式內部稱撤銷清單，需求 7）與雲端授權清單（v1.0.1）。

整個程式只有兩個檔案有網路程式碼：這裡，以及 ui/update_checker.py（檢查／下載程式更新）。
兩者都由 tests/test_license.py 的網路隔離測試把關：
- 只發出 HTTPS GET，網址固定寫在 scs/license_key.py（授權清單與維護狀態清單在同一個 GitHub Pages）
- 不附帶任何門市資料、帳號、機器碼或查詢參數：授權清單整份下載，在本機找出屬於自己的授權
- 下載內容必須有開發者簽章才會被採用

頻率：維護狀態清單約一天一次；還沒有授權（或授權不屬於這台電腦）時，每 5 分鐘看一次授權清單，
開發者在授權工具發布後幾分鐘內就會自動啟用；已有授權時授權清單也約一天看一次（例如開發者重新發布）。
"""
import os
import sqlite3
from datetime import datetime, timedelta

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from scs import clock, license as lic
from scs.db import get_setting

CHECK_EVERY = timedelta(hours=20)     # 成功後隔 20 小時再檢查（約一天一次）
WAIT_LICENSE_EVERY = timedelta(minutes=5)
POLL_MS = 5 * 60 * 1000
TIMEOUT_MS = 20_000
MAX_BYTES = 64 * 1024
MAX_BUNDLE_BYTES = 2 * 1024 * 1024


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
        self.bundle_url = lic.license_bundle_url()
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

    def bundle_due(self):
        last = get_setting(self.conn, "lic_bundle_last_attempt")
        waiting = not lic.check(self.conn).usable
        return self._older_than(last, WAIT_LICENSE_EVERY if waiting else CHECK_EVERY)

    def maybe_fetch(self):
        try:
            kinds = (["crl"] if self.due() else []) + (["bundle"] if self.bundle_due() else [])
            if kinds:
                self.fetch_now(kinds)
        except sqlite3.ProgrammingError:      # 資料庫已關閉（程式結束中）
            self.timer.stop()

    def fetch_now(self, kinds=("crl", "bundle")):
        if not self.url or self.reply is not None:
            return
        urls = {"crl": self.url, "bundle": self.bundle_url}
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
        kind = self.kind
        try:
            limit = MAX_BYTES if kind == "crl" else MAX_BUNDLE_BYTES
            if reply.error() != QNetworkReply.NoError:
                if kind == "crl":
                    lic.record_fetch_failure(self.conn, reply.errorString())
                    self.results.append((False, "無法連線下載維護狀態清單：" + reply.errorString()))
                elif reply.error() == QNetworkReply.ContentNotFoundError:
                    self.results.append((False, "開發者還沒有發布任何雲端授權"))
                else:
                    self.results.append((False, "無法連線下載授權清單：" + reply.errorString()))
                return
            data = bytes(reply.read(limit + 1))
            if len(data) > limit:
                if kind == "crl":
                    lic.record_fetch_failure(self.conn, "維護狀態清單檔案過大")
                self.results.append((False, "下載的檔案過大，已忽略"))
                return
            text = data.decode("utf-8", "replace")
            if kind == "crl":
                self.results.append(lic.apply_revocation_list(self.conn, text, source="download"))
            else:
                self.results.append(lic.apply_license_bundle(self.conn, text))
        except sqlite3.ProgrammingError:
            self.queue = []
        finally:
            reply.deleteLater()
            self._next()
