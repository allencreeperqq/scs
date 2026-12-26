"""申請退款（v1.1.8）：已繳費的報名要取消時使用。送出後由最高管理員在首頁核准，核准前一切照舊。"""
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
                               QSpinBox, QVBoxLayout)

from scs import clock
from scs.services import enrollments, payments
from ui import alerts
from ui.util import Dialog


class RefundDialog(Dialog):
    def __init__(self, conn, payment_id, course, parent=None):
        super().__init__(parent)
        self.setWindowTitle("申請退款")
        self.setMinimumWidth(500)
        today = clock.now().date()
        p = conn.execute("SELECT * FROM payments WHERE id = ?", (payment_id,)).fetchone()
        b = payments.balance(conn, payment_id, today)
        left = b.total - b.consumed
        future = enrollments.future_lessons(conn, payment_id)
        v = QVBoxLayout(self)
        t = QLabel(f"<b>{course}</b>　{p['paid_on']} 繳 {payments.describe(p)}，NT${p['amount']:,}<br/>"
                   f"已用掉 {b.consumed} 堂，還有 {left} 堂沒用" + (f"（其中 {future} 堂已排課）" if future else "")
                   + "。<br/>由<b>最高管理員</b>在首頁核准後才會生效；核准後剩下的堂數不能再用"
                   + ("，已排好還沒上的課會一併取消。" if future else "。"))
        t.setWordWrap(True)
        v.addWidget(t)
        f = QFormLayout()
        self.category = QComboBox()
        self.category.addItem("（請選擇）", None)
        for r in enrollments.REFUND_REASONS:
            self.category.addItem(r, r)
        self.detail = QLineEdit()
        self.detail.setPlaceholderText("補充說明（選「其他」時必填）")
        self.amount = QSpinBox()
        self.amount.setRange(0, p["amount"])
        self.amount.setSingleStep(100)
        self.amount.setPrefix("NT$ ")
        self.amount.setValue(enrollments.suggested_refund(conn, payment_id, today))
        hint = QLabel("預設依沒用掉的堂數比例計算，可以修改。")
        hint.setObjectName("muted")
        self.close_box = QCheckBox("核准後一併刪除這個報名課程")
        self.close_box.setChecked(True)
        f.addRow("退款原因 *", self.category)
        f.addRow("說明", self.detail)
        f.addRow("退款金額", self.amount)
        f.addRow("", hint)
        f.addRow("", self.close_box)
        v.addLayout(f)
        row = QHBoxLayout()
        row.addStretch()
        c, self.ok = QPushButton("取消"), QPushButton("送出申請")
        self.ok.setProperty("kind", "primary")
        c.setAutoDefault(False)
        self.ok.setDefault(True)
        c.clicked.connect(self.reject)
        self.ok.clicked.connect(self.accept)
        row.addWidget(c)
        row.addWidget(self.ok)
        v.addLayout(row)
        self.category.currentIndexChanged.connect(self.check)
        self.detail.textChanged.connect(self.check)
        self.check()

    def check(self, *_):
        cat = self.category.currentData()
        self.ok.setEnabled(bool(cat) and (cat != "其他" or bool(self.detail.text().strip())))


def ask_refund(parent, conn, session, payment_id, course):
    d = RefundDialog(conn, payment_id, course, parent)
    if d.exec() != QDialog.Accepted:
        return False
    return alerts.run(parent, enrollments.request_refund, conn, session, payment_id, d.category.currentData(),
                      d.detail.text(), d.amount.value(), d.close_box.isChecked(),
                      success="已送出退款申請，等最高管理員核准")[0]
