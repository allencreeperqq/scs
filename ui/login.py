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
        forgot = QPushButton("忘記最高管理員密碼？")
        forgot.setFlat(True)
        forgot.setAutoDefault(False)
        forgot.setStyleSheet("QPushButton{border:none;color:#2f6fb0;text-decoration:underline;background:transparent;}")
        forgot.clicked.connect(lambda: RootResetDialog(self.conn, self).exec())
        lay.addWidget(forgot)
        self.pw.returnPressed.connect(self.try_login)

    def try_login(self):
        try:
            self.session = auth.login(self.conn, self.user.text().strip(), self.pw.text())
        except SCSError as e:
            self.msg.setText(str(e))
            self.pw.clear()
            return
        self.accept()


class RootResetDialog(QDialog):
    """最高管理員忘記密碼：把機器碼給開發端 → 開發端寄來重設檔 → 在這裡匯入並設定新密碼。"""

    def __init__(self, conn, parent=None):
        super().__init__(parent)
        from scs import license as lic
        self.conn = conn
        self.setWindowTitle("重設最高管理員密碼")
        self.setMinimumWidth(460)
        lay = QVBoxLayout(self)
        t = QLabel("1. 把下面的「本機機器碼」提供給開發端，開發端會寄一份「重設檔」給你（3 天內有效、只能用一次）。\n"
                   "2. 選擇重設檔並設定新密碼。")
        t.setWordWrap(True)
        lay.addWidget(t)
        mid = QLineEdit(lic.machine_id())
        mid.setReadOnly(True)
        lay.addWidget(mid)
        form = QFormLayout()
        self.file = QLineEdit()
        self.file.setReadOnly(True)
        pick = QPushButton("選擇重設檔…")
        pick.setAutoDefault(False)
        pick.clicked.connect(self.pick)
        self.pw1, self.pw2 = QLineEdit(), QLineEdit()
        for w in (self.pw1, self.pw2):
            w.setEchoMode(QLineEdit.Password)
        form.addRow(pick, self.file)
        form.addRow("新密碼（至少 8 字）", self.pw1)
        form.addRow("再輸入一次", self.pw2)
        lay.addLayout(form)
        self.msg = QLabel("")
        self.msg.setStyleSheet("color:#c0392b;")
        self.msg.setWordWrap(True)
        lay.addWidget(self.msg)
        ok = QPushButton("重設密碼")
        ok.setProperty("kind", "primary")
        ok.setDefault(True)
        ok.clicked.connect(self.apply)
        lay.addWidget(ok)

    def pick(self):
        from pathlib import Path
        from PySide6.QtWidgets import QFileDialog
        path, _ = QFileDialog.getOpenFileName(self, "選擇重設檔", str(Path.home()), "重設檔 (*.txt);;所有檔案 (*)")
        if path:
            self.file.setText(path)

    def apply(self):
        from pathlib import Path
        from scs import license as lic
        if self.pw1.text() != self.pw2.text():
            self.msg.setText("兩次輸入的新密碼不一樣")
            return
        try:
            blob = Path(self.file.text()).read_text(encoding="utf-8") if self.file.text() else ""
            lic.reset_root_password(self.conn, blob, self.pw1.text())
        except (SCSError, OSError) as e:
            self.msg.setText(str(e) if str(e) else "請先選擇重設檔")
            return
        self.msg.setStyleSheet("color:#1e8449;")
        self.msg.setText("已重設最高管理員密碼，請用新密碼登入。")
        self.accept()


class SetupAdminDialog(QDialog):
    """第一次啟動：建立唯一的最高管理員。"""

    def __init__(self, conn, parent=None):
        super().__init__(parent)
        self.conn, self.user_id = conn, None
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
            self.user_id = auth.create_admin(self.conn, self.user.text(),
                                             self.name.text().strip() or self.user.text(), self.pw.text())
        except SCSError as e:
            self.msg.setText(str(e))
            return
        self.accept()
