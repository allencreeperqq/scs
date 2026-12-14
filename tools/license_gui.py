#!/usr/bin/env python3
"""SSMC（Student system of Music center）開發端授權工具（視窗版）——只在開發端電腦使用，不可交付給門市。

功能（v1.1.1）：產生授權金鑰（永久授權、綁門市名稱、不綁電腦）、停止／恢復更新維護（單一門市或全部）、
發布維護狀態清單到 GitHub Pages、產生開發者備援金鑰（門市忘記帳號密碼時用）。
私鑰與登記簿在 ~/.scs/（與 tools/license_tool.py 共用）。
"""
import base64
import sys
from pathlib import Path

if getattr(sys, "frozen", False):      # 打包後：模組在暫存資料夾
    sys.path.insert(0, str(Path(getattr(sys, "_MEIPASS", "."))))
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtGui import QColor, QFont  # noqa: E402
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QDialog, QHBoxLayout, QHeaderView,  # noqa: E402
                               QInputDialog, QLabel, QLineEdit, QMainWindow, QMessageBox, QPushButton,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from tools.license_tool import (DEFAULT_HOME, MACHINE_CHARS, Registry, build_crl, issue_key,  # noqa: E402
                                issue_support, load_key, public_b64, push_crl_to_pages, set_all_ended, set_revoked)

HOME = DEFAULT_HOME
KEY_PATH, REG_PATH = HOME / "developer_private.key", HOME / "registry.json"
OUT_DIR = Path.home() / "SCS授權檔"


def b64d(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def status_of(lic, reg):
    if lic.get("kind") != "store":
        return "已停用（舊制）", "#888888"           # v1.1.3 起門市程式只接受門市授權金鑰
    if lic["revoked"] or reg.data.get("all_ended"):
        return "已停止維護", "#c0392b"
    return "維護中", "#1e8449"


def machine_ok(m):
    return len(m) == 16 and not set(m) - MACHINE_CHARS


class KeyDialog(QDialog):
    """顯示金鑰＋複製按鈕。"""

    def __init__(self, title, head, key, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(640)
        v = QVBoxLayout(self)
        h = QLabel(head)
        h.setWordWrap(True)
        v.addWidget(h)
        box = QLineEdit(key)
        box.setReadOnly(True)
        box.setStyleSheet("font-family: Consolas, 'DejaVu Sans Mono', monospace; font-size: 13px;")
        v.addWidget(box)
        row = QHBoxLayout()
        row.addStretch()
        cp = QPushButton("複製金鑰")
        cp.clicked.connect(lambda: (QApplication.clipboard().setText(key), cp.setText("已複製 ✓")))
        ok = QPushButton("關閉")
        ok.clicked.connect(self.accept)
        row.addWidget(cp)
        row.addWidget(ok)
        v.addLayout(row)


class LicenseWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("SSMC 授權工具（開發端專用）")
        self.resize(1150, 620)
        w = QWidget()
        lay = QVBoxLayout(w)
        self.head = QLabel()
        self.head.setWordWrap(True)
        lay.addWidget(self.head)
        bar = QHBoxLayout()
        for text, fn in (("＋ 產生授權金鑰", self.issue), ("查看選取的金鑰", self.show_key),
                         ("停止更新維護（選取的）", self.revoke), ("恢復更新維護（選取的）", self.unrevoke),
                         ("全部停止更新維護…", self.end_all), ("產生開發者備援金鑰", self.support),
                         ("重新整理", self.refresh)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            bar.addWidget(b)
        bar.addStretch()
        lay.addLayout(bar)
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["狀態", "授權編號", "門市名稱", "綁定電腦", "產生日", "停止維護原因", "類型"])
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.verticalHeader().setVisible(False)
        lay.addWidget(self.table)
        note = QLabel("授權金鑰永久有效、只能在那台電腦使用。停止更新維護後會自動發布維護狀態清單到 GitHub Pages，"
                      "門市約一天內下載到後顯示「開發者已經停止更新維護該系統」（設定頁的程式更新也會顯示），"
                      "所有功能照常使用，只是不能再更新程式。")
        note.setWordWrap(True)
        note.setStyleSheet("color:#667;")
        lay.addWidget(note)
        self.setCentralWidget(w)
        self.refresh()

    # ----- 資料 -----
    def key(self):
        if not KEY_PATH.exists():
            QMessageBox.critical(self, "找不到私鑰", f"找不到 {KEY_PATH}\n請先在終端機執行：python tools/license_tool.py genkey")
            return None
        return load_key(KEY_PATH)

    def refresh(self):
        self.reg = Registry(REG_PATH)
        key_ok = KEY_PATH.exists()
        pub = public_b64(load_key(KEY_PATH)) if key_ok else "—"
        try:
            from scs.license_key import PUBLIC_KEY_B64, REVOCATION_URL
        except ImportError:
            PUBLIC_KEY_B64, REVOCATION_URL = "", ""
        match = "✔ 與程式內建公鑰相同" if key_ok and pub == PUBLIC_KEY_B64 else "⚠ 與程式內建公鑰不同（門市不會接受這把鑰匙簽的授權）"
        n_valid = sum(status_of(l, self.reg)[0] == "維護中" for l in self.reg.licenses)
        ended = (f"<br/><b style='color:#c0392b'>已發布「全部停止更新維護」（{self.reg.data.get('all_ended_at')}）</b>"
                 if self.reg.data.get("all_ended") else "")
        self.head.setText(f"<b>私鑰</b>：{KEY_PATH if key_ok else '（尚未產生）'}　{match if key_ok else ''}<br/>"
                          f"<b>維護狀態清單網址</b>：{REVOCATION_URL or '（未設定）'}<br/>"
                          f"<b>已產生</b> {len(self.reg.licenses)} 份，維護中 {n_valid} 份" + ended)
        rows = list(reversed(self.reg.licenses))
        self.rows = rows
        self.table.setRowCount(len(rows))
        for i, l in enumerate(rows):
            st, color = status_of(l, self.reg)
            vals = [st, l["license_id"], l["customer"],
                    "不綁電腦" if not l.get("machine") else "任何電腦" if l["machine"] == "*" else l["machine"],
                    l.get("issued_at") or "", l.get("reason") or "",
                    {"store": "門市金鑰（永久）", "key": "機器金鑰（永久）"}.get(l.get("kind"), "舊版授權檔")]
            for j, v in enumerate(vals):
                it = QTableWidgetItem(str(v))
                if j == 0:
                    it.setForeground(QColor(color))
                    f = QFont()
                    f.setBold(True)
                    it.setFont(f)
                self.table.setItem(i, j, it)

    def selected(self):
        r = self.table.currentRow()
        if 0 <= r < len(self.rows):
            return self.rows[r]
        QMessageBox.information(self, "請先選取", "請先在表格中選取一份授權")
        return None

    # ----- 動作 -----
    def issue(self):
        key = self.key()
        if key is None:
            return
        customer, ok = QInputDialog.getText(
            self, "產生授權金鑰",
            "門市名稱（會顯示在門市程式的視窗標題與報表上，門市要輸入一樣的名稱）：\n"
            "例如：某某音樂教室 本店")
        if not ok or not customer.strip():
            return
        from scs import keycode
        name = keycode.store_display(customer)
        if QMessageBox.question(self, "確認門市名稱",
                                f"門市名稱：「{name}」\n\n金鑰只對這個名稱有效，之後不能改名（要改就重新產生）。"
                                "確定產生？") != QMessageBox.Yes:
            return
        text, entry = issue_key(key, Registry(REG_PATH), name)
        self.refresh()
        KeyDialog("授權金鑰", f"授權編號 {entry['license_id']}：門市名稱「<b>{entry['customer']}</b>」（永久授權、不綁電腦）<br/>"
                  "把門市名稱和整串金鑰一起傳給門市：第一次設定時輸入，或由最高管理員在「系統管理 → 授權」輸入。",
                  text, self).exec()

    def show_key(self):
        l = self.selected()
        if not l:
            return
        if l.get("kind") != "store":
            QMessageBox.information(self, "舊制授權", "這是已停用的舊制授權（舊版授權檔或綁電腦的金鑰），"
                                    "門市程式不再接受。請用「產生授權金鑰」為這家門市產生新的門市授權金鑰。")
            return
        where = f"機器 {l['machine']}" if l.get("machine") else "門市名稱要輸入一樣"
        KeyDialog("授權金鑰", f"{l['license_id']}：「{l['customer']}」（{where}）", l["key"], self).exec()

    def end_all(self):
        reg = Registry(REG_PATH)
        if reg.data.get("all_ended"):
            if QMessageBox.question(self, "取消全部停止更新維護", "目前已發布「全部停止更新維護」。要取消，恢復所有門市的更新維護嗎？"
                                    ) == QMessageBox.Yes:
                set_all_ended(reg, False)
                self.refresh()
                self.publish(ask=False)
            return
        if QMessageBox.question(self, "全部停止更新維護",
                                "確定對「所有門市」發布停止更新維護？\n門市約一天內會收到，設定頁的程式更新會顯示"
                                "「開發者已經停止更新維護該系統」，所有功能照常使用，但不能再更新程式。") != QMessageBox.Yes:
            return
        set_all_ended(reg, True)
        self.refresh()
        self.publish(ask=False)

    def revoke(self):
        l = self.selected()
        if not l:
            return
        if l["revoked"]:
            QMessageBox.information(self, "已撤銷", "這份授權已經撤銷了")
            return
        reason, ok = QInputDialog.getText(self, "撤銷授權", f"撤銷 {l['license_id']}（{l['customer']}）的原因：")
        if not ok:
            return
        if QMessageBox.question(self, "確認撤銷", f"確定停止 {l['customer']} 的更新維護？\n門市仍可正常使用全部功能。按下後記得發布維護狀態清單。"
                                ) != QMessageBox.Yes:
            return
        set_revoked(Registry(REG_PATH), l["license_id"], True, reason)
        self.refresh()
        self.publish(ask=True)

    def unrevoke(self):
        l = self.selected()
        if not l or not l["revoked"]:
            return
        if QMessageBox.question(self, "恢復授權", f"恢復 {l['customer']} 的授權？") == QMessageBox.Yes:
            set_revoked(Registry(REG_PATH), l["license_id"], False)
            self.refresh()
            self.publish(ask=True)

    def publish(self, ask=False):
        if ask and QMessageBox.question(self, "發布維護狀態清單", "現在把新的維護狀態清單發布到 GitHub Pages？（門市約一天內會下載到）"
                                        ) != QMessageBox.Yes:
            return
        key = self.key()
        if key is None:
            return
        blob, payload = build_crl(key, Registry(REG_PATH))
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        (OUT_DIR / "revocation.txt").write_text(blob + "\n", encoding="utf-8")
        ok, msg = push_crl_to_pages(blob)
        text = (f"撤銷 {len(payload['revoked'])} 份授權，時間 {payload['issued_at']}\n{msg}\n\n"
                f"離線門市可用的檔案：{OUT_DIR / 'revocation.txt'}（在門市「系統管理 → 授權 → 匯入維護狀態清單檔」匯入）")
        (QMessageBox.information if ok else QMessageBox.warning)(self, "維護狀態清單", text)

    def support(self):
        key = self.key()
        if key is None:
            return
        machine, ok = QInputDialog.getText(self, "開發者備援金鑰",
                                           "門市的機器碼（門市在登入畫面帳號輸入 ssmc、按登入後會顯示）：")
        machine = machine.strip().lower()
        if not ok or not machine:
            return
        if not machine_ok(machine):
            QMessageBox.warning(self, "機器碼不正確", "機器碼應為 16 碼（0-9、a-f）")
            return
        hours, ok = QInputDialog.getInt(self, "開發者備援金鑰", "有效時數：", 24, 1, 168)
        if not ok:
            return
        text, expires = issue_support(key, machine, hours)
        KeyDialog("開發者備援金鑰", f"機器 {machine}，<b>{expires:%Y-%m-%d %H:%M}</b> 前有效，只能用一次。<br/>"
                  "門市在登入畫面帳號輸入 ssmc、按登入，貼上這串金鑰，就能修改任何帳號的登入帳號與密碼。"
                  "<br/>這把金鑰等同最高管理員的帳號救援權限，請只傳給確認過身分的門市負責人。", text, self).exec()


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    from PySide6.QtGui import QIcon
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    app.setWindowIcon(QIcon(str(base / "ui" / "assets" / "scs.png")))
    for fam in ("Microsoft JhengHei UI", "Noto Sans CJK TC"):
        f = QFont(fam, 10)
        if f.exactMatch() or fam == "Noto Sans CJK TC":
            app.setFont(f)
            break
    win = LicenseWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
