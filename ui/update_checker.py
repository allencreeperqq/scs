"""自動檢查程式更新（GitHub）與下載更新包。

・開程式 15 秒後檢查一次，之後每 20 小時一次；設定頁也可以按「立即檢查更新」
・只發出 HTTPS GET（網址固定在 scs/update_feed.py），不上傳任何資料；SCS_NO_NETWORK=1 時不連線
・開發者停止更新維護（撤銷或到期）後不再檢查
"""
import os
import sqlite3
from datetime import datetime, timedelta

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from scs import clock, guard, update_feed
from scs.db import get_setting

CHECK_EVERY = timedelta(hours=20)
POLL_MS = 60 * 60 * 1000
FIRST_CHECK_MS = 15_000
TIMEOUT_MS = 20_000
DOWNLOAD_TIMEOUT_MS = 120_000


def _request(url, timeout):
    req = QNetworkRequest(QUrl(url))
    req.setHeader(QNetworkRequest.UserAgentHeader, "DreamON")
    req.setAttribute(QNetworkRequest.RedirectPolicyAttribute, QNetworkRequest.NoLessSafeRedirectPolicy)
    req.setTransferTimeout(timeout)
    return req


class UpdateChecker(QObject):
    checked = Signal(bool, str)                 # (成功與否, 說明)
    progress = Signal(int, int)                 # 下載進度 (已下載, 全部)
    downloaded = Signal(str, str)               # (檔案路徑, 錯誤訊息；成功時為空字串)

    def __init__(self, conn, parent=None, url=None):
        super().__init__(parent)
        self.conn = conn
        self.url = url or update_feed.FEED_URL
        self.nam = QNetworkAccessManager(self)
        self.reply = None
        self.dl = None
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.maybe_check)

    @staticmethod
    def disabled():
        return bool(os.environ.get("SCS_NO_NETWORK"))

    def start(self):
        if self.disabled():
            return
        QTimer.singleShot(FIRST_CHECK_MS, self.maybe_check)
        self.timer.start(POLL_MS)

    def due(self):
        last = get_setting(self.conn, "update_last_attempt")
        return not last or datetime.now() - clock.parse_ts(last) >= CHECK_EVERY

    def maybe_check(self):
        try:
            if self.due() and not guard.status(self.conn).license.ended:
                self.check_now()
        except sqlite3.ProgrammingError:          # 資料庫已關閉（程式結束中）
            self.timer.stop()

    def check_now(self):
        if self.reply is not None:
            return False
        if self.disabled():
            self.checked.emit(False, "已關閉網路功能（SCS_NO_NETWORK）")
            return False
        self.reply = self.nam.get(_request(self.url, TIMEOUT_MS))
        self.reply.finished.connect(self._checked)
        return True

    def _checked(self):
        reply, self.reply = self.reply, None
        try:
            if reply.error() != QNetworkReply.NoError:
                ok, msg = update_feed.record_check(self.conn, error=reply.errorString())
            else:
                data = bytes(reply.read(update_feed.MAX_FEED_BYTES + 1))
                if len(data) > update_feed.MAX_FEED_BYTES:
                    ok, msg = update_feed.record_check(self.conn, error="更新資訊檔案過大")
                else:
                    ok, msg = update_feed.record_check(self.conn, data.decode("utf-8", "replace"))
            self.checked.emit(ok, msg)
        except sqlite3.ProgrammingError:
            pass
        finally:
            reply.deleteLater()

    # ----- 下載更新包 -----
    def download(self, feed, dest):
        """下載更新資訊裡的更新包到 dest，完成後發出 downloaded。"""
        if self.dl is not None:
            return False
        self.dl_feed, self.dl_dest = feed, dest
        self.dl = self.nam.get(_request(feed["package"]["url"], DOWNLOAD_TIMEOUT_MS))
        self.dl.downloadProgress.connect(self._progress)
        self.dl.finished.connect(self._downloaded)
        return True

    def cancel_download(self):
        if self.dl is not None:
            self.dl.abort()

    def _progress(self, got, total):
        if got > update_feed.MAX_PACKAGE_BYTES and self.dl is not None:
            self.dl.abort()
            return
        self.progress.emit(int(got), int(total))

    def _downloaded(self):
        reply, self.dl = self.dl, None
        try:
            if reply.error() != QNetworkReply.NoError:
                self.downloaded.emit("", "下載失敗：" + reply.errorString())
                return
            data = bytes(reply.readAll())
            try:
                update_feed.check_package(data, self.dl_feed)
                with open(self.dl_dest, "wb") as f:
                    f.write(data)
            except (ValueError, OSError) as e:
                self.downloaded.emit("", str(e))
                return
            self.downloaded.emit(str(self.dl_dest), "")
        finally:
            reply.deleteLater()
