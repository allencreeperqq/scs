"""我的帳號（v1.1.10）：登入的人自己改顯示名稱、自己改密碼。"""
from PySide6.QtWidgets import QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout

from scs import auth
from ui import alerts
from ui.util import Dialog


def _password():
    w = QLineEdit()
    w.setEchoMode(QLineEdit.Password)
    return w


class AccountDialog(Dialog):
    """self.session：改名後是新的 Session，主視窗關閉後拿去換掉目前的。"""

    def __init__(self, conn, session, parent=None):
        super().__init__(parent)
        self.conn, self.session = conn, session
        self.setWindowTitle("我的帳號")
        self.setMinimumWidth(440)
        v = QVBoxLayout(self)
        username = QLabel(f"登入帳號：{session.username}（{session.role_label}）")
        username.setObjectName("muted")
        v.addWidget(username)

        g = QGroupBox("顯示名稱")
        f = QFormLayout(g)
        self.name = QLineEdit(session.display_name)
        self.name.setMaxLength(auth.MAX_NAME_LEN)
        f.addRow("名稱", self.name)
        tip = QLabel("會顯示在簽到、交接和月報上，過去的紀錄也會一起顯示新名稱。登入帳號不變。")
        tip.setObjectName("muted")
        tip.setWordWrap(True)
        f.addRow(tip)
        self.save_name_btn = QPushButton("儲存名稱")
        self.save_name_btn.clicked.connect(self.save_name)
        f.addRow("", self.save_name_btn)
        v.addWidget(g)

        g = QGroupBox("密碼")
        f = QFormLayout(g)
        self.old, self.new, self.again = _password(), _password(), _password()
        f.addRow("目前的密碼", self.old)
        f.addRow("新密碼（至少 8 字）", self.new)
        f.addRow("再輸入一次", self.again)
        if session.is_admin:
            warn = QLabel("最高管理員的密碼也是報表的開啟密碼：改了之後，新產生的報表要用新密碼開啟。")
            warn.setObjectName("muted")
            warn.setWordWrap(True)
            f.addRow(warn)
        self.save_pw_btn = QPushButton("修改密碼")
        self.save_pw_btn.clicked.connect(self.save_password)
        f.addRow("", self.save_pw_btn)
        v.addWidget(g)

        row = QHBoxLayout()
        row.addStretch()
        close = QPushButton("關閉")
        close.clicked.connect(self.accept)
        row.addWidget(close)
        v.addLayout(row)
        self.name.returnPressed.connect(self.save_name)
        self.again.returnPressed.connect(self.save_password)
        for b in (self.save_name_btn, self.save_pw_btn, close):      # Enter 只做游標所在那一格的事
            b.setAutoDefault(False)

    def save_name(self):
        ok, s = alerts.run(self, auth.change_own_name, self.conn, self.session, self.name.text(),
                           success="已修改顯示名稱")
        if ok:
            self.session = s
            self.name.setText(s.display_name)

    def save_password(self):
        if self.new.text() != self.again.text():
            alerts.error(self, "兩次輸入的新密碼不一樣")
            return
        if alerts.run(self, auth.change_password, self.conn, self.session, self.old.text(), self.new.text(),
                      success="已修改密碼，下次登入請用新密碼")[0]:
            for w in (self.old, self.new, self.again):
                w.clear()
