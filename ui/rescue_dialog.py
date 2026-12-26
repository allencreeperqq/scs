"""顯示最高管理員救援碼（只顯示這一次），以及「從舊版升級還沒有救援碼」時補發。"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from scs import rescue
from ui.util import Dialog


class RescueCodeDialog(Dialog):
    def __init__(self, code, parent=None, reason=None):
        super().__init__(parent)
        self.setWindowTitle("最高管理員救援碼")
        self.setMinimumWidth(520)
        v = QVBoxLayout(self)
        if reason:
            r = QLabel(reason)
            r.setWordWrap(True)
            v.addWidget(r)
        t = QLabel("<b>請把下面的救援碼抄在紙上，和電腦分開妥善保管。</b><br/>"
                   "忘記最高管理員密碼時，在登入畫面按「忘記最高管理員密碼？」輸入救援碼，就能自己重設密碼。"
                   "<br/>系統不會再顯示這組救援碼；用過一次後會自動換一組新的。")
        t.setWordWrap(True)
        v.addWidget(t)
        self.code = QLabel(code)
        self.code.setAlignment(Qt.AlignCenter)
        self.code.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.code.setStyleSheet("font-family: Consolas, 'DejaVu Sans Mono', monospace; font-size: 24px;"
                                "font-weight: bold; letter-spacing: 2px; padding: 14px;"
                                "border: 2px dashed #d9822b;")
        v.addWidget(self.code)
        self.check = QCheckBox("我已經把救援碼抄下來了")
        v.addWidget(self.check)
        row = QHBoxLayout()
        row.addStretch()
        self.ok = QPushButton("確定")
        self.ok.setProperty("kind", "primary")
        self.ok.setEnabled(False)
        self.ok.clicked.connect(self.accept)
        self.check.toggled.connect(self.ok.setEnabled)
        row.addWidget(self.ok)
        v.addLayout(row)

    def reject(self):          # 沒勾選前不能用 Esc 或關閉鈕略過
        if self.check.isChecked():
            super().reject()


def ensure_rescue_code(conn, user_id, parent=None):
    """最高管理員登入時：還沒有救援碼（從舊版升級）就產生並顯示。"""
    row = conn.execute("SELECT role FROM users WHERE id = ?", (user_id,)).fetchone()
    if row is None or row["role"] != "admin" or rescue.has_code(conn):
        return
    code = rescue.issue(conn, user_id)
    RescueCodeDialog(code, parent, "系統已新增「救援碼」功能，已為您產生第一組救援碼。").exec()
