"""每天下載一次開發端的維護狀態清單（程式內部稱撤銷清單，需求 7）。

整個程式只有兩個檔案有網路程式碼：這裡，以及 ui/update_checker.py（檢查／下載程式更新）。
兩者都由 tests/test_license.py 的網路隔離測試把關：
- 只發出 HTTPS GET，網址固定寫在 scs/license_key.py（門市無法修改）
- 不附帶任何門市資料、帳號、機器碼或查詢參數
- 下載內容必須有開發端簽章才會被採用
"""
import os
import sqlite3
from datetime import datetime, timedelta

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from scs import clock, license as lic
from scs.db import get_setting

CHECK_EVERY = timedelta(hours=20)     # 成功後隔 20 小時再檢查（約一天一次）
POLL_MS = 60 * 60 * 1000              # 每小時看一次是否該檢查（失敗時也會在一小時後重試）
TIMEOUT_MS = 20_000
MAX_BYTES = 64 * 1024


class RevocationFetcher(QObject):
    updated = Signal(bool, str)   # (是否有變動, 說明)

    def __init__(self, conn, parent=None):
        super().__init__(parent)
        self.conn = conn
        self.url = lic.revocation_url()
        self.nam = QNetworkAccessManager(self)
        self.reply = None
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.maybe_fetch)

    def start(self):
        if not self.url or os.environ.get("SCS_NO_NETWORK"):
            return
        QTimer.singleShot(5_000, self.maybe_fetch)
        self.timer.start(POLL_MS)

    def due(self):
        last = get_setting(self.conn, "crl_last_download")
        return not last or datetime.now() - clock.parse_ts(last) >= CHECK_EVERY

    def maybe_fetch(self):
        try:
            if self.due():
                self.fetch_now()
        except sqlite3.ProgrammingError:      # 資料庫已關閉（程式結束中）
            self.timer.stop()

    def fetch_now(self):
        if not self.url or self.reply is not None:
            return
        req = QNetworkRequest(QUrl(self.url))
        req.setHeader(QNetworkRequest.UserAgentHeader, "SCS")
        req.setAttribute(QNetworkRequest.RedirectPolicyAttribute, QNetworkRequest.NoLessSafeRedirectPolicy)
        req.setTransferTimeout(TIMEOUT_MS)
        self.reply = self.nam.get(req)
        self.reply.finished.connect(self._done)

    def _done(self):
        reply, self.reply = self.reply, None
        try:
            if reply.error() != QNetworkReply.NoError:
                lic.record_fetch_failure(self.conn, reply.errorString())
                self.updated.emit(False, "無法連線下載維護狀態清單：" + reply.errorString())
                return
            data = bytes(reply.read(MAX_BYTES + 1))
            if len(data) > MAX_BYTES:
                lic.record_fetch_failure(self.conn, "維護狀態清單檔案過大")
                self.updated.emit(False, "維護狀態清單檔案過大，已忽略")
                return
            changed, msg = lic.apply_revocation_list(self.conn, data.decode("utf-8", "replace"), source="download")
            self.updated.emit(changed, msg)
        finally:
            reply.deleteLater()
