"""申請延長時間（v1.1.0）：選擇原因（「其他」要填寫說明）與天數（v1.1.4：7／14／21／30 天），送出後由管理員以上在首頁核准。

學生頁（選取一筆繳費）和課堂視窗（請假的課）都用這個視窗。
"""
from PySide6.QtWidgets import (QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
                               QVBoxLayout)

from scs import clock
from scs.config import DEFAULT_EXTENSION_DAYS, EXTENSION_DAY_CHOICES
from scs.services import leave, payments
from ui import alerts
from ui.util import Dialog


class ExtensionDialog(Dialog):
    def __init__(self, conn, payment_id, default_category=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("申請延長時間")
        self.setMinimumWidth(460)
        b = payments.balance(conn, payment_id, clock.now().date())
        v = QVBoxLayout(self)
        self.until = b.valid_until
        t = QLabel(f"這筆繳費目前到期日 <b>{b.valid_until.isoformat()}</b>，還有 {b.total - b.consumed} 堂沒用完。<br/>"
                   "要由管理員以上在首頁核准才會生效；核准後還需要的話可以再申請。")
        t.setWordWrap(True)
        v.addWidget(t)
        f = QFormLayout()
        self.category = QComboBox()
        self.category.addItems(leave.EXTENSION_REASONS)
        if default_category in leave.EXTENSION_REASONS:
            self.category.setCurrentText(default_category)
        self.days = QComboBox()
        for d in EXTENSION_DAY_CHOICES:
            self.days.addItem(f"{d} 天", d)
        self.days.setCurrentIndex(EXTENSION_DAY_CHOICES.index(DEFAULT_EXTENSION_DAYS))
        self.preview = QLabel()
        self.detail = QLineEdit()
        self.detail.setPlaceholderText("補充說明（選「其他」時必填）")
        f.addRow("原因", self.category)
        f.addRow("說明", self.detail)
        f.addRow("延長", self.days)
        f.addRow("", self.preview)
        v.addLayout(f)
        row = QHBoxLayout()
        row.addStretch()
        c, ok = QPushButton("取消"), QPushButton("送出申請")
        ok.setProperty("kind", "primary")
        c.clicked.connect(self.reject)
        ok.clicked.connect(self.accept)
        row.addWidget(c)
        row.addWidget(ok)
        v.addLayout(row)
        self.ok = ok
        self.category.currentTextChanged.connect(self._refresh)
        self.detail.textChanged.connect(self._refresh)
        self.days.currentIndexChanged.connect(self._refresh)
        self._refresh()

    def _refresh(self):
        from datetime import timedelta
        new = self.until + timedelta(days=self.days.currentData())
        self.preview.setText(f"核准後到期日：{self.until.isoformat()} → <b>{new.isoformat()}</b>")
        self.ok.setEnabled(self.category.currentText() != "其他" or bool(self.detail.text().strip()))


def ask_extension(parent, conn, session, payment_id, default_category=None):
    """顯示申請視窗並送出；成功回傳 True。"""
    d = ExtensionDialog(conn, payment_id, default_category, parent)
    if d.exec() != QDialog.Accepted:
        return False
    return alerts.run(parent, leave.request_extension, conn, session, payment_id, d.category.currentText(),
                      d.detail.text(), days=d.days.currentData(), success="已送出申請，等待管理員以上核准")[0]
