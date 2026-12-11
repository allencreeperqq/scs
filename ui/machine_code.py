"""顯示本機機器碼＋「複製」按鈕（系統管理 → 授權、首頁的「尚未取得授權」都用）。"""
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLineEdit, QPushButton, QWidget

from scs import license as lic


class MachineCodeRow(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        self.code = QLineEdit(lic.machine_id())
        self.code.setReadOnly(True)
        self.code.setStyleSheet("font-family: Consolas, 'DejaVu Sans Mono', monospace; font-size: 15px;")
        h.addWidget(self.code)
        b = QPushButton("複製機器碼")
        b.clicked.connect(self.copy)
        h.addWidget(b)
        self.button = b

    def copy(self):
        QApplication.clipboard().setText(self.code.text())
        self.button.setText("已複製 ✓")
