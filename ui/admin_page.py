"""系統管理：依權限顯示分頁。

最高管理員：帳號、教室與時段、授權、稽核紀錄；管理員：教室與時段。
"""
from pathlib import Path

from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
                               QPushButton,
                               QTabWidget, QVBoxLayout, QWidget)

from scs import audit, auth, guard, license as lic
from scs.services import admin, lessons, people
from ui import alerts
from ui.people_pages import FormDialog, fill, line, table


class EquipmentPicker(QWidget):
    """教室設備：用勾選的（v1.1.6）。以前手動輸入的其他標籤也列出來，保持勾選，不會遺失。"""

    def __init__(self, equipment_tags=""):
        super().__init__()
        have = [t for t in people.normalize_tags(equipment_tags).split(",") if t]
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        self.boxes = {}
        for t in list(people.EQUIPMENT) + [x for x in have if x not in people.EQUIPMENT]:
            cb = QCheckBox(people.EQUIPMENT.get(t, t))
            cb.setChecked(t in have)
            h.addWidget(cb)
            self.boxes[t] = cb
        h.addStretch()

    def value(self):
        return ",".join(t for t, cb in self.boxes.items() if cb.isChecked())


class AdminPage(QWidget):
    def __init__(self, conn, get_session):
        super().__init__()
        self.conn, self.get_session = conn, get_session
        lay = QVBoxLayout(self)
        s = get_session()
        h = QLabel(f"系統管理（{s.role_label}）")
        h.setObjectName("h1")
        lay.addWidget(h)
        self.tabs = QTabWidget()
        lay.addWidget(self.tabs)
        for perm, build, name in (("user_manage", self.users_tab, "帳號"), ("room_manage", self.rooms_tab, "教室與時段"),
                                  ("license_import", self.license_tab, "授權"), ("backup_restore", self.backup_tab, "備份與還原"),
                                  ("audit_view", self.audit_tab, "稽核紀錄")):
            if s.can(perm):
                self.tabs.addTab(build(), name)
            elif perm == "user_manage" and s.can("staff_password_reset"):      # 管理員：只能重設職員密碼
                self.tabs.addTab(self.staff_tab(), "職員密碼")

    def select_tab(self, name):
        for i in range(self.tabs.count()):
            if self.tabs.tabText(i) == name:
                self.tabs.setCurrentIndex(i)

    # ----- 帳號 -----
    def users_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        row = QHBoxLayout()
        for text, fn in (("＋ 新增帳號", self.add_user), ("變更選取帳號的角色", self.change_role),
                         ("停用／啟用選取帳號", self.toggle_user), ("重設職員密碼…", self.reset_password)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch()
        v.addLayout(row)
        self.users = table(["帳號", "名稱", "角色", "狀態", "建立時間"])
        v.addWidget(self.users)
        note = QLabel("角色：最高管理員（只有一個）＞ 管理員 ＞ 職員。\n"
                      "管理員可以：核准延長、補核對、撤銷已完成課堂、刪除老師、管理教室與時段、調整設定、重設職員的密碼。\n"
                      "只有最高管理員可以：管理帳號、匯入授權、查看稽核紀錄。所有人的操作（包含最高管理員）都會列入月報。")
        note.setObjectName("muted")
        note.setWordWrap(True)
        v.addWidget(note)
        self.load_users()
        return w

    def load_users(self):
        self.user_rows = admin.list_users(self.conn, self.get_session())
        fill(self.users, [[u["username"], u["display_name"], auth.ROLE_LABELS[u["role"]],
                           "啟用" if u["is_active"] else "停用", u["created_at"]] for u in self.user_rows])

    # ----- 職員密碼（管理員） -----
    def staff_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        row = QHBoxLayout()
        b = QPushButton("重設選取職員的密碼…")
        b.setProperty("kind", "primary")
        b.clicked.connect(self.reset_password)
        row.addWidget(b)
        row.addStretch()
        v.addLayout(row)
        self.users = table(["帳號", "名稱", "狀態"])
        self.users.doubleClicked.connect(lambda _i: self.reset_password())
        v.addWidget(self.users)
        note = QLabel("職員忘記密碼時，選取帳號後設定新密碼，再請本人登入。登入錯誤太多次被鎖住的帳號也會一起解除。\n"
                      "只能重設一般職員的密碼；每次重設都會列入月報（不會記錄密碼內容）。")
        note.setObjectName("muted")
        note.setWordWrap(True)
        v.addWidget(note)
        self.load_staff()
        return w

    def load_staff(self):
        self.user_rows = [dict(u, role="staff") for u in auth.list_staff(self.conn, self.get_session())]
        fill(self.users, [[u["username"], u["display_name"], "啟用" if u["is_active"] else "停用"]
                          for u in self.user_rows])

    def reset_password(self):
        r = self.users.currentRow()
        if not 0 <= r < len(self.user_rows):
            alerts.error(self, "請先在表格中選取一個職員帳號")
            return
        u = self.user_rows[r]
        if u["role"] != "staff":
            alerts.error(self, "這裡只能重設一般職員的密碼")
            return
        p1, p2 = QLineEdit(), QLineEdit()
        p1.setEchoMode(QLineEdit.Password)
        p2.setEchoMode(QLineEdit.Password)
        d = FormDialog(f"重設「{u['display_name']}」的密碼",
                       [("p1", "新密碼（至少 8 字）", p1), ("p2", "再輸入一次", p2)], self)
        if d.exec() != QDialog.Accepted:
            return
        if p1.text() != p2.text():
            alerts.error(self, "兩次輸入的新密碼不一樣")
            return
        own = alerts.confirm_critical(self, "重設職員密碼", f"確定重設「{u['display_name']}」的密碼？",
                                      "原本的密碼會立刻失效。請輸入您自己的登入密碼確認。")
        if own is None:
            return
        alerts.run(self, auth.reset_staff_password, self.conn, self.get_session(), u["id"], p1.text(), own,
                   success=f"已重設，請「{u['display_name']}」用新密碼登入")

    @staticmethod
    def role_combo(current="staff"):
        c = QComboBox()
        for r in auth.ASSIGNABLE_ROLES:
            c.addItem(auth.ROLE_LABELS[r], r)
        c.setCurrentIndex(max(0, c.findData(current)))
        return c

    def add_user(self):
        pw = QLineEdit()
        pw.setEchoMode(QLineEdit.Password)
        role = self.role_combo()
        d = FormDialog("新增帳號", [("u", "帳號", line()), ("n", "名稱", line()), ("r", "角色", role),
                                   ("p", "初始密碼（至少 8 字）", pw)], self)
        if d.exec() == QDialog.Accepted and alerts.run(self, auth.create_user, self.conn, self.get_session(),
                                                       d.text("u"), d.text("n") or d.text("u"), pw.text(),
                                                       role.currentData(), success="已新增帳號")[0]:
            self.load_users()

    def change_role(self):
        r = self.users.currentRow()
        if not 0 <= r < len(self.user_rows):
            alerts.error(self, "請先在表格中選取一個帳號")
            return
        u = self.user_rows[r]
        if u["role"] == "admin":
            alerts.error(self, "最高管理員的角色不能變更")
            return
        role = self.role_combo(u["role"])
        d = FormDialog(f"變更「{u['display_name']}」的角色", [("r", "角色", role)], self)
        if d.exec() == QDialog.Accepted and role.currentData() != u["role"]:
            if alerts.confirm_important(self, "變更角色", f"確定把「{u['display_name']}」改為"
                                                         f"「{auth.ROLE_LABELS[role.currentData()]}」？"):
                if alerts.run(self, auth.set_user_role, self.conn, self.get_session(), u["id"], role.currentData(),
                              success="已變更角色")[0]:
                    self.load_users()

    def toggle_user(self):
        r = self.users.currentRow()
        if not 0 <= r < len(self.user_rows):
            return
        u = self.user_rows[r]
        if alerts.confirm_important(self, "變更帳號狀態", f"確定{'停用' if u['is_active'] else '啟用'}「{u['display_name']}」？"):
            if alerts.run(self, auth.set_user_active, self.conn, self.get_session(), u["id"], not u["is_active"],
                          success="已更新")[0]:
                self.load_users()

    # ----- 教室與時段 -----
    def rooms_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        row = QHBoxLayout()
        b = QPushButton("＋ 新增教室")
        b.clicked.connect(self.add_room)
        row.addWidget(b)
        e = QPushButton("編輯選取的教室…")
        e.clicked.connect(self.edit_room)
        row.addWidget(e)
        k = QPushButton("切換選取教室：一般教室 ⇄ 練團室")
        k.clicked.connect(self.toggle_room_kind)
        row.addWidget(k)
        dl = QPushButton("刪除選取的教室…")
        dl.clicked.connect(self.delete_room)
        row.addWidget(dl)
        row.addStretch()
        v.addLayout(row)
        self.rooms = table(["教室", "類型", "設備"])
        self.rooms.doubleClicked.connect(lambda _i: self.edit_room())
        v.addWidget(self.rooms)
        tip = QLabel("鋼琴課只能排進有勾「鋼琴」的教室，爵士鼓課只能排進有勾「鼓組」的教室。"
                     "雙擊教室可以編輯。刪除的教室之後如果還有已排的課或租借，要先調到別間或取消。")
        tip.setObjectName("muted")
        tip.setWordWrap(True)
        v.addWidget(tip)
        self.load_rooms()
        v.addWidget(QLabel("<b>營業時段</b>（每節 1 小時，從 30 分開始）"))
        row2 = QHBoxLayout()
        sl = [f"{h:02d}:30" for h in range(6, 23)]
        self.first, self.last = QComboBox(), QComboBox()
        self.first.addItems(sl)
        self.last.addItems(sl)
        cur = lessons.slots(self.conn)
        self.first.setCurrentText(cur[0])
        self.last.setCurrentText(cur[-1])
        row2.addWidget(QLabel("第一節"))
        row2.addWidget(self.first)
        row2.addWidget(QLabel("最後一節"))
        row2.addWidget(self.last)
        sb = QPushButton("儲存時段")
        sb.clicked.connect(self.save_slots)
        row2.addWidget(sb)
        row2.addStretch()
        v.addLayout(row2)
        return w

    def load_rooms(self):
        self.room_rows = people.list_rooms(self.conn)
        fill(self.rooms, [[r["name"], people.ROOM_KINDS[r["kind"]], people.equipment_text(r["equipment_tags"])] for r in self.room_rows])

    def add_room(self):
        kind = QComboBox()
        for key, label in people.ROOM_KINDS.items():
            kind.addItem(label, key)
        d = FormDialog("新增教室", [("n", "名稱", line()), ("k", "類型（練團室可以出租）", kind),
                                   ("t", "設備（可複選）", EquipmentPicker())], self)
        if d.exec() == QDialog.Accepted and alerts.run(self, people.create_room, self.conn, self.get_session(),
                                                       d.text("n"), d.w["t"].value(), kind=kind.currentData(),
                                                       success="已新增教室")[0]:
            self.load_rooms()

    def selected_room(self):
        i = self.rooms.currentRow()
        if not 0 <= i < len(self.room_rows):
            alerts.error(self, "請先在表格中選取一間教室")
            return None
        return self.room_rows[i]

    def edit_room(self):
        r = self.selected_room()
        if r is None:
            return
        kind = QComboBox()
        for key, label in people.ROOM_KINDS.items():
            kind.addItem(label, key)
        kind.setCurrentIndex(max(0, kind.findData(r["kind"])))
        d = FormDialog(f"編輯教室：{r['name']}", [("n", "名稱", line(r["name"])), ("k", "類型（練團室可以出租）", kind),
                                              ("t", "設備（可複選）", EquipmentPicker(r["equipment_tags"]))], self)
        if d.exec() == QDialog.Accepted:
            ok, changed = alerts.run(self, people.update_room, self.conn, self.get_session(), r["id"], d.text("n"),
                                     d.w["t"].value(), kind.currentData())
            if ok:
                alerts.info(self, "已更新教室" if changed else "沒有變動")
                self.load_rooms()

    def delete_room(self):
        r = self.selected_room()
        if r is None:
            return
        reason = alerts.ask_reason(self, "刪除教室", f"確定刪除「{r['name']}」？",
                                   "過去在這間教室上過的課、租借紀錄都會保留並照常顯示；之後就不能再排進這間教室。\n"
                                   "以後用同樣的名稱新增教室，會把它重新啟用。")
        if reason is not None and alerts.run(self, people.delete_room, self.conn, self.get_session(), r["id"],
                                             reason, success="已刪除教室")[0]:
            self.load_rooms()

    def toggle_room_kind(self):
        i = self.rooms.currentRow()
        if not 0 <= i < len(self.room_rows):
            alerts.error(self, "請先在表格中選取一間教室")
            return
        r = self.room_rows[i]
        new = "lesson" if r["kind"] == "band" else "band"
        if alerts.confirm(self, "變更教室類型", f"把「{r['name']}」改為{people.ROOM_KINDS[new]}？"):
            if alerts.run(self, people.set_room_kind, self.conn, self.get_session(), r["id"], new, success="已變更")[0]:
                self.load_rooms()

    def save_slots(self):
        if alerts.confirm_important(self, "變更營業時段", f"第一節 {self.first.currentText()}、最後一節 {self.last.currentText()}"):
            alerts.run(self, admin.set_slots, self.conn, self.get_session(), self.first.currentText(),
                       self.last.currentText(), success="已更新時段")

    # ----- 授權 -----
    def license_tab(self):
        import scs
        w = QWidget()
        v = QVBoxLayout(w)
        dev = QLabel(f"{scs.APP_NAME}　" + scs.developer_html())
        dev.setOpenExternalLinks(True)
        v.addWidget(dev)
        self.lic_label = QLabel()
        self.lic_label.setWordWrap(True)
        v.addWidget(self.lic_label)
        v.addWidget(QLabel("輸入開發者給的「門市名稱」與「授權金鑰」，按「啟用授權」。"
                           "授權永久有效、不綁電腦：換電腦或重灌後輸入同一組即可。"))
        nrow = QHBoxLayout()
        nrow.addWidget(QLabel("門市名稱"))
        self.store_edit = QLineEdit()
        self.store_edit.setPlaceholderText("和開發者登記的名稱一樣，例如：某某音樂教室 本店")
        nrow.addWidget(self.store_edit)
        v.addLayout(nrow)
        krow = QHBoxLayout()
        krow.addWidget(QLabel("授權金鑰"))
        self.key_edit = QLineEdit()
        self.key_edit.setPlaceholderText("貼上授權金鑰，例如 GAAAA-AB2CD-……（整串複製貼上即可）")
        self.key_edit.setStyleSheet("font-family: Consolas, 'DejaVu Sans Mono', monospace;")
        krow.addWidget(self.key_edit)
        b = QPushButton("啟用授權")
        b.setProperty("kind", "primary")
        b.clicked.connect(self.import_license)
        krow.addWidget(b)
        v.addLayout(krow)
        row = QHBoxLayout()
        c = QPushButton("立即檢查維護狀態")
        c.clicked.connect(self.check_crl)
        row.addWidget(c)
        d = QPushButton("匯入維護狀態清單檔（離線）…")
        d.clicked.connect(self.import_crl)
        row.addWidget(d)
        row.addStretch()
        v.addLayout(row)
        self.crl_label = QLabel()
        self.crl_label.setWordWrap(True)
        self.crl_label.setObjectName("muted")
        v.addWidget(self.crl_label)
        rrow = QHBoxLayout()
        self.rescue_label = QLabel()
        rrow.addWidget(self.rescue_label)
        rb2 = QPushButton("重新產生救援碼…")
        rb2.setToolTip("救援碼可能被別人看到、或想換一組時使用（舊的救援碼會作廢）")
        rb2.clicked.connect(self.regenerate_rescue)
        rb2.setEnabled(self.get_session().is_admin)
        rrow.addWidget(rb2)
        rrow.addStretch()
        v.addLayout(rrow)
        note = QLabel("授權金鑰由開發者依門市名稱產生，永久有效、不綁電腦（換電腦或重灌後輸入同一組即可）。"
                      "系統每天會從固定網址「只下載」一次開發者簽章的維護狀態清單，不會上傳任何資料。"
                      "開發者停止更新維護後，本軟體仍可正常使用，只是不能再更新程式。"
                      "還沒輸入授權金鑰、門市名稱與金鑰對不上，或仍是舊制授權時，系統為唯讀模式。")
        note.setWordWrap(True)
        v.addWidget(note)

        # ----- 程式更新（不必重新安裝） -----
        up = QFrame()
        up.setObjectName("card")
        uv = QVBoxLayout(up)
        uv.addWidget(QLabel("<b style='font-size:16px'>程式更新</b>"))
        self.update_label = QLabel()
        self.update_label.setWordWrap(True)
        uv.addWidget(self.update_label)
        urow = QHBoxLayout()
        ub = QPushButton("匯入更新包…")
        ub.setProperty("kind", "primary")
        ub.clicked.connect(self.import_update)
        urow.addWidget(ub)
        rb = QPushButton("回復到安裝時的版本")
        rb.clicked.connect(self.rollback_update)
        urow.addWidget(rb)
        urow.addStretch()
        uv.addLayout(urow)
        un = QLabel("一般請到「設定 → 程式更新」直接下載安裝；沒有網路時，可以把「SSMC-Update-版本.scsupd」"
                    "帶到這台電腦，在這裡匯入。更新前會自動備份資料庫；只接受開發端簽章的更新包。"
                    "若更新需要新版執行環境，會提示改用完整安裝檔。開發者停止更新維護後不能再更新。")
        un.setObjectName("muted")
        un.setWordWrap(True)
        uv.addWidget(un)
        v.addWidget(up)
        v.addStretch()
        self.load_license()
        self.load_update_info()
        return w

    # ----- 備份與還原 -----
    def backup_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        self.backup_label = QLabel()
        self.backup_label.setWordWrap(True)
        v.addWidget(self.backup_label)
        row = QHBoxLayout()
        for text, fn, kind in (("立即備份", self.backup_now, "primary"), ("設定第二個備份位置…", self.set_extra_dir, None),
                               ("開啟備份資料夾", self.open_backup_dir, None),
                               ("還原選取的備份…", self.restore_backup, "danger")):
            b = QPushButton(text)
            if kind:
                b.setProperty("kind", kind)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch()
        v.addLayout(row)
        self.backup_table = table(["備份檔", "時間", "大小"])
        v.addWidget(self.backup_table)
        note = QLabel("每天第一次開程式會自動備份，保留最近 30 份（設定頁可調整）。建議設定「第二個備份位置」到隨身碟或外接硬碟，"
                      "電腦硬碟壞掉或中毒時才救得回來。還原會先把目前的資料另存一份「還原前」備份，再整份換成選取的備份。")
        note.setObjectName("muted")
        note.setWordWrap(True)
        v.addWidget(note)
        self.load_backups()
        return w

    def load_backups(self):
        from datetime import datetime
        from scs import backup
        from scs.services.prefs import get_prefs
        p = get_prefs(self.conn)
        st = backup.status(self.conn)
        root = backup.backup_root(self.conn)
        self.backup_label.setText(
            f"上次自動備份：<b>{st['last_at'] or '尚未備份'}</b><br/>備份資料夾：{root or '（暫存資料庫，無法備份）'}<br/>"
            f"第二個備份位置：{p['backup_extra_dir'] or '（未設定）'}"
            + (f"<br/><span style='color:#c0392b'>{st['error']}</span>" if st["error"] else ""))
        self.backup_files = backup.list_backups(self.conn, p["backup_extra_dir"]) if root else []
        fill(self.backup_table, [[f.name, datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d %H:%M"),
                                  f"{size / 1024 / 1024:.1f} MB"] for f, size in self.backup_files])

    def backup_now(self):
        from scs import backup
        root = backup.backup_root(self.conn)
        if root is None:
            alerts.error(self, "目前使用的是暫存資料庫，無法備份")
            return
        ok, path = alerts.run(self, backup.make_backup, self.conn, root / "manual", backup.PREFIX_MANUAL)
        if ok:
            from scs.db import transaction
            with transaction(self.conn):
                audit.log(self.conn, self.get_session().user_id, "backup.manual", after={"file": str(path)})
            alerts.info(self, "已備份")
            self.load_backups()

    def set_extra_dir(self):
        from scs.services import prefs
        d = QFileDialog.getExistingDirectory(self, "選擇第二個備份位置（例如隨身碟）", str(Path.home()))
        if d and alerts.run(self, prefs.save_prefs, self.conn, self.get_session(), {"backup_extra_dir": d},
                            success="已設定第二個備份位置")[0]:
            self.load_backups()

    def open_backup_dir(self):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        from scs import backup
        root = backup.backup_root(self.conn)
        if root:
            root.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(root)))

    def restore_backup(self):
        from scs import backup
        i = self.backup_table.currentRow()
        if not 0 <= i < len(self.backup_files):
            alerts.error(self, "請先在表格中選取要還原的備份")
            return
        chosen = self.backup_files[i][0]
        tmp = None
        try:
            path, tmp = self._open_backup(chosen)
            if path is None:
                return
            self._restore_from(chosen, path)
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)

    def _open_backup(self, chosen):
        """加密備份（第二備份位置的 *.db.enc）先解密到暫存檔。回傳 (要還原的檔案, 暫存檔)；取消回傳 (None, None)。"""
        from scs import backup, backup_crypto
        if not backup_crypto.is_encrypted(chosen):
            return chosen, None
        tmp_dir = backup.backup_root(self.conn) / "restore_tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        tmp = tmp_dir / chosen.name.removesuffix(backup_crypto.SUFFIX)
        password = None
        while True:
            try:
                backup_crypto.decrypt_file(self.conn, chosen, tmp, password)
                return tmp, tmp
            except backup_crypto.NeedPassword as e:
                password, ok = QInputDialog.getText(self, "加密的備份", str(e), QLineEdit.Password)
                if not ok:
                    return None, None
            except OSError as e:
                alerts.error(self, e, "無法使用這個備份")
                return None, None

    def _restore_from(self, chosen, path):
        from scs import anchor, backup
        try:
            info = backup.inspect_backup(path)
        except OSError as e:
            alerts.error(self, e, "無法使用這個備份")
            return
        pw = alerts.confirm_critical(
            self, "還原備份", f"把整個資料庫換成這份備份？\n{chosen.name}",
            f"備份內有 {info['students']} 位學生，最後一筆紀錄時間 {info['last_activity']}。\n"
            "目前的資料會先另存一份「還原前」備份；還原後程式會重新開啟。", type_text="還原")
        if pw is None:
            return
        if not alerts.run(self, auth.reauthenticate, self.conn, self.get_session(), pw)[0]:
            return
        before = anchor.current(self.conn)            # 還原是合法的倒退：把還原前的稽核錨點記下來（審查 S6）
        try:
            safety, _ = backup.restore(self.conn, path)
        except OSError as e:
            alerts.error(self, e, "還原失敗")
            return
        from scs.db import transaction
        with transaction(self.conn):
            audit.log(self.conn, self.get_session().user_id, "backup.restore",
                      after={"from": str(chosen), "safety": str(safety), "before_anchor": before},
                      summary=f"從備份還原資料庫：{chosen.name}")
        anchor.save(self.conn)
        alerts.confirm(self, "已還原", f"已還原 {chosen.name}。\n還原前的資料另存在：{safety}\n\n按「確認」重新開啟程式。")
        self.restart()

    # ----- 程式更新 -----
    @staticmethod
    def updates_home():
        from ui.update_install import updates_home
        return updates_home()

    def load_update_info(self):
        import scs
        from scs import updater
        src = {"bundled": "安裝版", "update": "更新包", "dev": "開發模式（直接執行原始碼）"}[updater.code_source()]
        rt = updater.runtime_version()
        lines = [f"目前版本：<b>{scs.__version__}</b>（{src}）　執行環境：{rt if rt is not None else '—'}"]
        try:
            ups = updater.installed_updates(self.updates_home())
        except OSError:
            ups = []
        if ups:
            lines.append("已匯入的更新包：" + "、".join(v for v, _, _ in ups))
        self.update_label.setText("<br/>".join(lines))

    def import_update(self):
        from scs import updater
        from ui import update_install
        if not update_install.can_install(self, self.conn, self.get_session()):
            return
        path, _ = QFileDialog.getOpenFileName(self, "選擇更新包", str(Path.home() / "Downloads"),
                                              f"更新包 (*{updater.SUFFIX});;所有檔案 (*)")
        if path and update_install.install(self, self.conn, self.get_session(), path):
            self.load_update_info()

    def rollback_update(self):
        from ui import update_install
        if update_install.rollback(self, self.conn, self.get_session()):
            self.load_update_info()

    def restart(self):
        from ui.update_install import restart
        restart()

    def load_license(self):
        st = guard.status(self.conn)
        p = st.license.payload or {}
        import scs
        msg = (f"<span style='color:{scs.RED}'>{st.license.message}</span>" if st.license.ended
               else st.license.message)
        self.lic_label.setText(f"<b>{msg}</b><br/>授權編號：{p.get('license_id', '—')}　"
                               f"授權期限：{st.license.expiry_text if p else '—'}"
                               + (f"　門市名稱：<b>{p['store_name']}</b>" if p.get("store_name") else "")
                               + (f"　客戶：{p['customer']}" if p.get("customer") else ""))
        if p.get("store_name") and not self.store_edit.text():
            self.store_edit.setText(p["store_name"])
        from scs import rescue
        ri = rescue.info(self.conn)
        self.rescue_label.setText(f"最高管理員救援碼：{'已於 ' + ri['created_at'][:16] + ' 產生' if ri else '尚未產生（最高管理員登入時會產生）'}")
        r = lic.revocation_status(self.conn)
        self.crl_label.setText(
            f"維護狀態清單網址：{r['url'] or '（未設定，不做線上檢查）'}<br/>"
            f"目前清單時間：{r['list_issued_at'] or '—'}　最後成功下載：{r['last_success'] or '—'}"
            + (f"<br/>最後一次失敗：{r['last_error']}（{r['last_attempt']}）" if r["last_error"] else ""))

    def regenerate_rescue(self):
        from scs import rescue
        from ui.rescue_dialog import RescueCodeDialog
        pw = alerts.confirm_critical(self, "重新產生救援碼", "請輸入您的登入密碼。",
                                     "舊的救援碼會立刻作廢，請抄下新的救援碼。")
        if pw is None:
            return
        ok, code = alerts.run(self, rescue.regenerate, self.conn, self.get_session(), pw)
        if ok:
            RescueCodeDialog(code, self, "已產生新的救援碼，舊的救援碼已作廢。").exec()
            self.load_license()

    def import_license(self):
        key = self.key_edit.text().strip()
        if not key:
            alerts.error(self, "請先貼上開發者給的授權金鑰")
            return
        if alerts.run(self, lic.import_license_key, self.conn, self.get_session(), key, self.store_edit.text(),
                      success="授權已啟用")[0]:
            self.key_edit.clear()
            self.load_license()
            if hasattr(self.window(), "refresh_title"):
                self.window().refresh_title()

    def check_crl(self):
        f = self.window().fetcher if hasattr(self.window(), "fetcher") else None
        if f is None or not f.url:
            alerts.error(self, "沒有設定維護狀態清單網址")
            return
        f.updated.connect(self._crl_done)
        f.fetch_now()

    def _crl_done(self, _changed, msg):
        self.window().fetcher.updated.disconnect(self._crl_done)
        alerts.info(self, msg)
        self.load_license()

    def import_crl(self):
        path, _ = QFileDialog.getOpenFileName(self, "選擇維護狀態清單檔", str(Path.home()), "維護狀態清單 (*.txt);;所有檔案 (*)")
        if not path or not alerts.confirm(self, "匯入維護狀態清單", "匯入開發者提供的維護狀態清單檔？"):
            return
        from scs.auth import require
        if alerts.run(self, require, self.get_session(), "license_import")[0]:
            _, msg = lic.apply_revocation_list(self.conn, Path(path).read_text(encoding="utf-8"))
            alerts.info(self, msg)
            self.load_license()

    # ----- 稽核 -----
    def audit_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        row = QHBoxLayout()
        b = QPushButton("重新整理")
        b.clicked.connect(self.load_audit)
        c = QPushButton("檢查紀錄是否被竄改")
        c.clicked.connect(self.verify)
        f = QPushButton("核對月報上的稽核指紋…")
        f.setToolTip("每份月報上方印有「稽核指紋：第 N 筆 #xxxx」，拿紙本或 history 裡的舊總表來核對，"
                     "就能發現事後被刪改的紀錄")
        f.clicked.connect(self.check_fingerprint)
        row.addWidget(b)
        row.addWidget(c)
        row.addWidget(f)
        row.addStretch()
        v.addLayout(row)
        self.audit = table(["時間", "操作者", "動作", "對象", "摘要"])
        v.addWidget(self.audit)
        self.load_audit()
        return w

    def load_audit(self):
        rows = admin.recent_audit(self.conn, self.get_session())
        fill(self.audit, [[r["ts"], r["by_name"] or "系統", r["action"],
                           f"{r['entity'] or ''} {r['entity_id'] or ''}", r["summary"] or ""] for r in rows])

    def check_fingerprint(self):
        n, ok = QInputDialog.getInt(self, "核對稽核指紋", "月報上印的「第 N 筆」的 N：", 1, 1, 10_000_000)
        if not ok:
            return
        h, ok = QInputDialog.getText(self, "核對稽核指紋", "月報上印的指紋（# 後面那串）：")
        if not ok:
            return
        match, msg = audit.check_fingerprint(self.conn, n, h.strip().lstrip("#"))
        (alerts.info if match else alerts.error)(self, msg)

    def verify(self):
        bad = audit.verify_chain(self.conn)
        if bad is None:
            alerts.info(self, "稽核紀錄完整，未被竄改")
        else:
            alerts.error(self, f"第 {bad} 筆之後的稽核紀錄已被竄改！", "稽核紀錄異常")
