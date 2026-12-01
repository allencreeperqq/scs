from PySide6.QtWidgets import QDialog, QFormLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout

from scs import auth
from scs.errors import SCSError


class LoginDialog(QDialog):
    def __init__(self, conn, title="登入", hint=None, parent=None):
        super().__init__(parent)
        self.conn, self.session = conn, None
        import scs
        self.setWindowTitle(f"{scs.APP_NAME} — {title}")
        self.setMinimumWidth(380)
        lay = QVBoxLayout(self)
        h = QLabel(scs.APP_NAME)
        h.setObjectName("h1")
        lay.addWidget(h)
        if hint:
            m = QLabel(hint)
            m.setObjectName("muted")
            m.setWordWrap(True)
            lay.addWidget(m)
        form = QFormLayout()
        self.user = QLineEdit()
        self.pw = QLineEdit()
        self.pw.setEchoMode(QLineEdit.Password)
        form.addRow("帳號", self.user)
        form.addRow("密碼", self.pw)
        lay.addLayout(form)
        self.msg = QLabel("")
        self.msg.setStyleSheet("color:#c0392b;")
        lay.addWidget(self.msg)
        btn = QPushButton("登入")
        btn.setProperty("kind", "primary")
        btn.setDefault(True)
        btn.clicked.connect(self.try_login)
        lay.addWidget(btn)
        self.pw.returnPressed.connect(self.try_login)

    def try_login(self):
        try:
            self.session = auth.login(self.conn, self.user.text().strip(), self.pw.text())
        except SCSError as e:
            self.msg.setText(str(e))
            self.pw.clear()
            return
        self.accept()


class SetupAdminDialog(QDialog):
    """第一次啟動：建立唯一的最高管理員。"""

    def __init__(self, conn, parent=None):
        super().__init__(parent)
        self.conn = conn
        self.setWindowTitle("首次設定 — 建立最高管理員")
        self.setMinimumWidth(420)
        lay = QVBoxLayout(self)
        t = QLabel("第一次使用：請建立最高管理員帳號。\n系統只允許一個最高管理員，負責帳號管理、授權、稽核紀錄。")
        t.setWordWrap(True)
        lay.addWidget(t)
        form = QFormLayout()
        self.user, self.name, self.pw, self.pw2 = QLineEdit(), QLineEdit(), QLineEdit(), QLineEdit()
        for w in (self.pw, self.pw2):
            w.setEchoMode(QLineEdit.Password)
        form.addRow("帳號", self.user)
        form.addRow("顯示名稱", self.name)
        form.addRow("密碼（至少 8 字）", self.pw)
        form.addRow("再次輸入密碼", self.pw2)
        lay.addLayout(form)
        self.msg = QLabel("")
        self.msg.setStyleSheet("color:#c0392b;")
        lay.addWidget(self.msg)
        b = QPushButton("建立")
        b.setProperty("kind", "primary")
        b.clicked.connect(self.create)
        lay.addWidget(b)

    def create(self):
        if self.pw.text() != self.pw2.text():
            self.msg.setText("兩次密碼不一致")
            return
        try:
            auth.create_admin(self.conn, self.user.text(), self.name.text().strip() or self.user.text(),
                              self.pw.text())
        except SCSError as e:
            self.msg.setText(str(e))
            return
        self.accept()
