from PySide6.QtWidgets import QFormLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout

from scs import auth
from scs.errors import SCSError
from ui.util import Dialog


class LoginDialog(Dialog):
    def __init__(self, conn, title="登入", hint=None, parent=None):
        super().__init__(parent)
        self.conn, self.session = conn, None
        import scs
        from scs import license as lic
        store = lic.store_name(conn)
        self.setWindowTitle((f"{store}｜" if store else "") + f"{scs.APP_SHORT} — {title}")
        self.setMinimumWidth(380)
        lay = QVBoxLayout(self)
        h = QLabel(store or scs.APP_NAME)
        h.setObjectName("h1")
        lay.addWidget(h)
        if store:
            sub = QLabel(f"{scs.APP_NAME}（{scs.APP_SHORT}）")
            sub.setObjectName("muted")
            lay.addWidget(sub)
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
        from scs import support
        if support.is_support_username(self.user.text()) and not self.conn.execute(
                "SELECT 1 FROM users WHERE lower(username) = ?", (support.USERNAME,)).fetchone():
            SupportDialog(self.conn, self.pw.text(), self).exec()
            self.pw.clear()
            return
        try:
            self.session = auth.login(self.conn, self.user.text().strip(), self.pw.text())
        except SCSError as e:
            self.msg.setText(str(e))
            self.pw.clear()
            return
        self.accept()


class RootResetDialog(Dialog):
    """最高管理員忘記密碼：用建立最高管理員時抄下的救援碼自己重設。
    救援碼也遺失：請開發者協助，用開發者備援帳號（帳號 ssmc＋備援金鑰）修改帳號密碼。
    """

    def __init__(self, conn, parent=None):
        super().__init__(parent)
        from scs import support
        self.conn = conn
        self.setWindowTitle("重設最高管理員密碼")
        self.setMinimumWidth(500)
        v = QVBoxLayout(self)
        t = QLabel("輸入建立最高管理員時抄下的「救援碼」，再設定新密碼。\n"
                   "用過的救援碼會作廢，系統會馬上給您一組新的救援碼。")
        t.setWordWrap(True)
        v.addWidget(t)
        f = QFormLayout()
        self.code = QLineEdit()
        self.code.setPlaceholderText("例如 ABCDE-FGH23-JKLMN-PQRS4")
        self.r1, self.r2 = QLineEdit(), QLineEdit()
        for x in (self.r1, self.r2):
            x.setEchoMode(QLineEdit.Password)
        f.addRow("救援碼", self.code)
        f.addRow("新密碼（至少 8 字）", self.r1)
        f.addRow("再輸入一次", self.r2)
        v.addLayout(f)
        b = QPushButton("用救援碼重設密碼")
        b.setProperty("kind", "primary")
        b.clicked.connect(self.apply_code)
        v.addWidget(b)
        n = QLabel(f"救援碼也遺失了：請聯絡開發者，開發者會給您一組「備援金鑰」。在登入畫面的帳號輸入 "
                   f"<b>{support.USERNAME}</b>、按登入，貼上備援金鑰後就能修改帳號與密碼。<br/>"
                   "重設後，以前加密的報表 PDF 仍要用當時的密碼打開。")
        n.setObjectName("muted")
        n.setWordWrap(True)
        v.addWidget(n)
        self.msg = QLabel("")
        self.msg.setStyleSheet("color:#c0392b;")
        self.msg.setWordWrap(True)
        v.addWidget(self.msg)

    def apply_code(self):
        from scs import rescue
        from ui.rescue_dialog import RescueCodeDialog
        if self.r1.text() != self.r2.text():
            self.msg.setText("兩次輸入的新密碼不一樣")
            return
        try:
            new_code = rescue.reset_with_code(self.conn, self.code.text(), self.r1.text())
        except SCSError as e:
            self.msg.setText(str(e))
            return
        RescueCodeDialog(new_code, self, "密碼已重設。剛才的救援碼已經作廢，這是新的救援碼：").exec()
        self.accept()


class SupportDialog(Dialog):
    """開發者備援帳號（v1.1.0）：貼上開發者給的備援金鑰 → 帳號救援選單（修改任何帳號的登入帳號與密碼）。"""

    def __init__(self, conn, key="", parent=None):
        super().__init__(parent)
        from PySide6.QtWidgets import QStackedWidget, QWidget
        from ui.machine_code import MachineCodeRow
        self.conn, self.grant = conn, None
        self.setWindowTitle("開發者備援帳號 — 帳號救援")
        self.setMinimumWidth(620)
        lay = QVBoxLayout(self)
        self.stack = QStackedWidget()
        lay.addWidget(self.stack)

        # ----- 第 1 步：輸入備援金鑰 -----
        w = QWidget()
        v = QVBoxLayout(w)
        t = QLabel("這是開發者協助門市找回帳號用的登入方式。<br/>"
                   "1. 把下面的「本機機器碼」傳給開發者。<br/>"
                   "2. 開發者確認身分後會給您一串「備援金鑰」（有效期限內只能用一次）。<br/>"
                   "3. 貼在下面，按「進入帳號救援」。")
        t.setWordWrap(True)
        v.addWidget(t)
        v.addWidget(MachineCodeRow(self))
        self.key = QLineEdit(key if len(key or "") > 40 else "")
        self.key.setPlaceholderText("貼上備援金鑰（整串複製貼上即可）")
        self.key.setStyleSheet("font-family: Consolas, 'DejaVu Sans Mono', monospace;")
        v.addWidget(self.key)
        b = QPushButton("進入帳號救援")
        b.setProperty("kind", "primary")
        b.clicked.connect(self.enter)
        v.addWidget(b)
        v.addStretch()
        self.stack.addWidget(w)

        # ----- 第 2 步：帳號救援 -----
        w = QWidget()
        v = QVBoxLayout(w)
        warn = QLabel("您正在使用開發者備援帳號。這裡的每一個修改都會寫進稽核紀錄與月報。")
        warn.setStyleSheet("color:#c0392b;font-weight:bold;")
        warn.setWordWrap(True)
        v.addWidget(warn)
        from PySide6.QtWidgets import QComboBox
        f = QFormLayout()
        self.account = QComboBox()
        self.account.currentIndexChanged.connect(self.pick)
        self.new_user = QLineEdit()
        self.p1, self.p2 = QLineEdit(), QLineEdit()
        for x in (self.p1, self.p2):
            x.setEchoMode(QLineEdit.Password)
        self.p1.setPlaceholderText("不改密碼請留空")
        f.addRow("帳號", self.account)
        f.addRow("登入帳號（可修改）", self.new_user)
        f.addRow("新密碼（至少 8 字）", self.p1)
        f.addRow("再輸入一次", self.p2)
        v.addLayout(f)
        self.state = QLabel("")
        self.state.setObjectName("muted")
        v.addWidget(self.state)
        b = QPushButton("儲存這個帳號")
        b.setProperty("kind", "primary")
        b.clicked.connect(self.save)
        v.addWidget(b)
        n = QLabel("儲存時也會重新啟用被停用的帳號、解除登入鎖定。完成後關閉視窗，用新的帳號密碼登入。")
        n.setObjectName("muted")
        n.setWordWrap(True)
        v.addWidget(n)
        v.addStretch()
        self.stack.addWidget(w)

        self.msg = QLabel("")
        self.msg.setStyleSheet("color:#c0392b;")
        self.msg.setWordWrap(True)
        lay.addWidget(self.msg)
        close = QPushButton("關閉")
        close.setAutoDefault(False)
        close.clicked.connect(self.accept)
        lay.addWidget(close)

    def enter(self):
        from scs import support
        try:
            self.grant = support.unlock(self.conn, self.key.text())
        except SCSError as e:
            self.msg.setText(str(e))
            return
        self.msg.setText("")
        self.load()
        self.stack.setCurrentIndex(1)

    def load(self, select_id=None):
        from scs import support
        from scs.auth import ROLE_LABELS
        self.rows = support.list_accounts(self.conn, self.grant)
        self.account.blockSignals(True)
        self.account.clear()
        for r in self.rows:
            self.account.addItem(f"{ROLE_LABELS[r['role']]}：{r['display_name']}（{r['username']}）"
                                 + ("　已停用" if not r["is_active"] else ""), r["id"])
            if r["id"] == select_id:
                self.account.setCurrentIndex(self.account.count() - 1)
        self.account.blockSignals(False)
        self.pick()

    def pick(self):
        i = self.account.currentIndex()
        if 0 <= i < len(self.rows):
            r = self.rows[i]
            self.new_user.setText(r["username"])
            self.p1.clear()
            self.p2.clear()
            self.state.setText(("帳號已停用。" if not r["is_active"] else "")
                               + (f"登入鎖定到 {r['locked_until'][11:16]}。" if r["locked_until"] else ""))

    def save(self):
        from scs import support
        self.msg.setStyleSheet("color:#c0392b;")
        if self.p1.text() != self.p2.text():
            self.msg.setText("兩次輸入的新密碼不一樣")
            return
        uid = self.account.currentData()
        try:
            summary = support.update_account(self.conn, self.grant, uid, self.new_user.text(), self.p1.text() or None)
        except SCSError as e:
            self.msg.setText(str(e))
            return
        self.msg.setStyleSheet("color:#1e8449;")
        self.msg.setText("已儲存：" + summary)
        self.load(uid)


class SetupAdminDialog(Dialog):
    """第一次啟動：建立唯一的最高管理員。"""

    def __init__(self, conn, parent=None):
        super().__init__(parent)
        self.conn, self.user_id, self.rescue_code = conn, None, None
        self.setWindowTitle("首次設定 — 建立最高管理員")
        self.setMinimumWidth(420)
        lay = QVBoxLayout(self)
        t = QLabel("第一次使用：請輸入開發者給的門市名稱與授權金鑰，並建立最高管理員帳號。\n"
                   "門市名稱會顯示在視窗標題與報表上。系統只允許一個最高管理員，負責帳號管理、授權、稽核紀錄。")
        t.setWordWrap(True)
        lay.addWidget(t)
        form = QFormLayout()
        self.store, self.key = QLineEdit(), QLineEdit()
        self.store.setPlaceholderText("和開發者登記的名稱一樣")
        self.key.setPlaceholderText("整串複製貼上，例如 GAAAA-AB2CD-……")
        self.key.setStyleSheet("font-family: Consolas, 'DejaVu Sans Mono', monospace;")
        form.addRow("門市名稱", self.store)
        form.addRow("授權金鑰", self.key)
        self.user, self.name, self.pw, self.pw2 = QLineEdit(), QLineEdit(), QLineEdit(), QLineEdit()
        for w in (self.pw, self.pw2):
            w.setEchoMode(QLineEdit.Password)
        form.addRow("最高管理員帳號", self.user)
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
        from scs import license as lic
        if self.pw.text() != self.pw2.text():
            self.msg.setText("兩次密碼不一致")
            return
        key = self.key.text().strip()
        try:
            if key:
                lic.verify_license_key(key, self.store.text())       # 先確認名稱＋金鑰對得上，再建立帳號
            else:
                from PySide6.QtWidgets import QMessageBox
                if QMessageBox.question(self, "沒有授權金鑰",
                                        "沒有輸入授權金鑰，系統會是唯讀模式（只能檢視、匯出）。\n"
                                        "之後可以由最高管理員到「系統管理 → 授權」輸入。\n\n確定先不輸入？"
                                        ) != QMessageBox.Yes:
                    return
            self.user_id = auth.create_admin(self.conn, self.user.text(),
                                             self.name.text().strip() or self.user.text(), self.pw.text())
            from scs import rescue
            self.rescue_code = rescue.issue(self.conn, self.user_id)
            if key:
                lic.activate_license_key(self.conn, self.user_id, key, self.store.text())
        except SCSError as e:
            self.msg.setText(str(e))
            return
        self.accept()
