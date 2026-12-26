"""軟體授權使用契約視窗。

・建立最高管理員之後馬上跳出；契約更新版本後，最高管理員下次登入時再跳出
・要把契約捲到最底、勾選「我已詳細閱讀並同意以上全部條款」，才能按「同意並繼續」
・第一次：按「不同意」會關閉程式（下次最高管理員登入時會再詢問）
・契約改版（第九條）：按「不同意」可以繼續使用目前版本，但同意之前不能安裝程式更新；下次登入會再詢問
・read_only=True：設定頁「查看授權契約」用，只有「關閉」
"""
from PySide6.QtWidgets import QCheckBox, QDialog, QHBoxLayout, QLabel, QPushButton, QTextBrowser, QVBoxLayout

from scs import agreement
from ui.util import Dialog


class AgreementDialog(Dialog):
    def __init__(self, parent=None, read_only=False, accepted_by=None, revision=False):
        super().__init__(parent)
        self.setWindowTitle(agreement.TITLE)
        self.resize(640, 680)
        v = QVBoxLayout(self)
        head = QLabel(f"<b style='font-size:16px'>{agreement.TITLE}</b>")
        v.addWidget(head)
        if not read_only:
            tip = QLabel("授權使用契約已經修改，請詳細閱讀新版內容，捲到最下方後勾選同意。"
                         "不同意者可以繼續使用目前的版本，但不能再安裝程式更新。" if revision else
                         "請詳細閱讀以下契約，捲到最下方後勾選同意，才能繼續使用。")
            tip.setWordWrap(True)
            v.addWidget(tip)
        self.text = QTextBrowser()
        self.text.setPlainText(agreement.TEXT)
        v.addWidget(self.text, 1)
        row = QHBoxLayout()
        if read_only:
            if accepted_by:
                row.addWidget(QLabel(f"已由 {accepted_by['by']} 於 {accepted_by['at'][:16]} 同意（{accepted_by['version']} 版）"))
            row.addStretch()
            close = QPushButton("關閉")
            close.clicked.connect(self.accept)
            row.addWidget(close)
            v.addLayout(row)
            return
        self.check = QCheckBox("我已詳細閱讀並同意以上全部條款")
        self.check.setEnabled(False)
        v.addWidget(self.check)
        self.hint = QLabel("（請先把契約捲到最下方）")
        self.hint.setObjectName("muted")
        v.addWidget(self.hint)
        no = QPushButton("不同意（繼續使用目前版本，不再更新）" if revision else "不同意（關閉程式）")
        no.clicked.connect(self.reject)
        self.ok = QPushButton("同意並繼續")
        self.ok.setProperty("kind", "primary")
        self.ok.setEnabled(False)
        self.ok.clicked.connect(self.accept)
        row.addWidget(no)
        row.addStretch()
        row.addWidget(self.ok)
        v.addLayout(row)
        self.check.toggled.connect(self.ok.setEnabled)
        bar = self.text.verticalScrollBar()
        bar.valueChanged.connect(self._scrolled)
        bar.rangeChanged.connect(lambda *_: self._scrolled())

    def _scrolled(self, *_):
        bar = self.text.verticalScrollBar()
        if bar.value() >= bar.maximum() - 4:
            self.check.setEnabled(True)
            self.hint.hide()


def ensure_accepted(conn, user_id, parent=None):
    """最高管理員還沒同意目前版本的契約 → 跳出契約。回傳 False 表示要關閉程式（第一次就不同意）。其他角色直接回傳 True。"""
    row = conn.execute("SELECT role FROM users WHERE id = ?", (user_id,)).fetchone()
    if row is None or row["role"] != "admin" or agreement.accepted(conn):
        return True
    revision = agreement.ever_accepted(conn)
    if AgreementDialog(parent, revision=revision).exec() != QDialog.Accepted:
        return revision                 # 改版時不同意：照常使用目前版本（只是不能更新）
    agreement.accept(conn, user_id)
    return True
