#!/usr/bin/env python3
"""DreamON Class system 開發端授權工具（視窗版）——只在開發端電腦使用，不可交付給門市。

功能：查看已簽發的授權與「有效到何時」、簽發新授權、撤銷／恢復、產生撤銷清單、檢查授權檔。
私鑰與登記簿在 ~/.scs/（與 tools/license_tool.py 共用）。
"""
import base64
import json
import sys
from datetime import date, timedelta
from pathlib import Path

if getattr(sys, "frozen", False):      # 打包後：模組在暫存資料夾
    sys.path.insert(0, str(Path(getattr(sys, "_MEIPASS", "."))))
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QDate, Qt, QUrl  # noqa: E402
from PySide6.QtGui import QColor, QDesktopServices, QFont  # noqa: E402
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QDateEdit, QDialog,  # noqa: E402
                               QFileDialog, QFormLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit,
                               QMainWindow, QMessageBox, QPushButton, QRadioButton, QSpinBox, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from tools.license_tool import (DEFAULT_HOME, Registry, build_crl, issue_license, load_key, public_b64,  # noqa: E402
                                issue_root_reset, mark_cloud, publish_cloud, push_crl_to_pages, set_revoked)

HOME = DEFAULT_HOME
KEY_PATH, REG_PATH = HOME / "developer_private.key", HOME / "registry.json"
OUT_DIR = Path.home() / "SCS授權檔"


def b64d(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def status_of(lic, today):
    if lic["revoked"]:
        return "已停止維護", "#c0392b"
    if lic["expires_on"] and lic["expires_on"] < today.isoformat():
        return "已過期", "#888888"
    return "有效", "#1e8449"


def valid_until_text(lic, today):
    if lic["revoked"]:
        return f"已於 {str(lic.get('revoked_at') or '')[:10]} 撤銷"
    if not lic["expires_on"]:
        return "不限期（直到撤銷）"
    left = (date.fromisoformat(lic["expires_on"]) - today).days
    return f"{lic['expires_on']}（{'剩 ' + str(left) + ' 天' if left >= 0 else '已過期 ' + str(-left) + ' 天'}）"


class IssueDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("簽發新授權")
        self.setMinimumWidth(460)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.customer = QLineEdit()
        self.customer.setPlaceholderText("例如：某某音樂教室 本店")
        self.machine = QLineEdit()
        self.machine.setPlaceholderText("門市「系統管理 → 授權」顯示的 16 碼機器碼；留空 = 任何電腦都能用")
        form.addRow("客戶名稱", self.customer)
        form.addRow("機器碼", self.machine)
        self.kind = QButtonGroup(self)
        self.r_forever, self.r_months, self.r_date = (QRadioButton("不限期（直到我撤銷）"), QRadioButton("有效月數"),
                                                       QRadioButton("指定到期日"))
        self.r_forever.setChecked(True)
        self.months = QSpinBox()
        self.months.setRange(1, 120)
        self.months.setValue(1)
        self.months.setSuffix(" 個月")
        self.until = QDateEdit(calendarPopup=True)
        self.until.setDisplayFormat("yyyy-MM-dd")
        d = date.today() + timedelta(days=30)
        self.until.setDate(QDate(d.year, d.month, d.day))
        box = QVBoxLayout()
        for rb in (self.r_forever, self.r_months, self.r_date):
            self.kind.addButton(rb)
        box.addWidget(self.r_forever)
        h1 = QHBoxLayout()
        h1.addWidget(self.r_months)
        h1.addWidget(self.months)
        h1.addStretch()
        box.addLayout(h1)
        h2 = QHBoxLayout()
        h2.addWidget(self.r_date)
        h2.addWidget(self.until)
        h2.addStretch()
        box.addLayout(h2)
        form.addRow("期限", box)
        lay.addLayout(form)
        self.cloud = QCheckBox("發布到 GitHub：門市連上網路後幾分鐘內自動啟用（不必傳授權檔）")
        self.cloud.setChecked(True)
        lay.addWidget(self.cloud)
        row = QHBoxLayout()
        row.addStretch()
        c, ok = QPushButton("取消"), QPushButton("簽發")
        c.clicked.connect(self.reject)
        ok.clicked.connect(self.accept)
        c.setAutoDefault(False)
        ok.setDefault(True)
        row.addWidget(c)
        row.addWidget(ok)
        lay.addLayout(row)

    def expires_on(self):
        if self.r_forever.isChecked():
            return None
        if self.r_months.isChecked():
            return (date.today() + timedelta(days=round(self.months.value() * 30.4))).isoformat()
        return self.until.date().toPython().isoformat()


class LicenseWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("DreamON Class system 授權工具（開發端專用）")
        self.resize(1150, 620)
        w = QWidget()
        lay = QVBoxLayout(w)
        self.head = QLabel()
        self.head.setWordWrap(True)
        lay.addWidget(self.head)
        bar = QHBoxLayout()
        for text, fn in (("＋ 簽發新授權", self.issue), ("發布選取的授權到 GitHub", self.publish_selected), ("停止更新維護（選取的授權）", self.revoke), ("恢復更新維護", self.unrevoke),
                         ("發布維護狀態清單到 GitHub Pages", self.publish), ("產生最高管理員重設檔", self.root_reset), ("檢查授權檔…", self.inspect), ("開啟授權檔資料夾", self.open_dir),
                         ("重新整理", self.refresh)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            bar.addWidget(b)
        bar.addStretch()
        lay.addLayout(bar)
        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels(["狀態", "授權編號", "客戶", "機器碼", "簽發（激活）日", "有效到", "撤銷原因",
                                              "期限類型"])
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.verticalHeader().setVisible(False)
        lay.addWidget(self.table)
        note = QLabel("停止更新維護＝從 GitHub 下架授權：按下後要發布維護狀態清單，門市下載到後會顯示"
                      "「開發者已經停止更新維護該系統，本軟體仍可正常使用」，但不能再更新程式（v0.8 起）。"
                      "「有效到」= 維護到期日（可以取得更新到哪一天）。")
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
        today = date.today()
        key_ok = KEY_PATH.exists()
        pub = public_b64(load_key(KEY_PATH)) if key_ok else "—"
        try:
            from scs.license_key import PUBLIC_KEY_B64, REVOCATION_URL
        except ImportError:
            PUBLIC_KEY_B64, REVOCATION_URL = "", ""
        match = "✔ 與程式內建公鑰相同" if key_ok and pub == PUBLIC_KEY_B64 else "⚠ 與程式內建公鑰不同（門市不會接受這把鑰匙簽的授權）"
        n_valid = sum(status_of(l, today)[0] == "有效" for l in self.reg.licenses)
        self.head.setText(f"<b>私鑰</b>：{KEY_PATH if key_ok else '（尚未產生）'}　{match if key_ok else ''}<br/>"
                          f"<b>撤銷清單網址</b>：{REVOCATION_URL or '（未設定，門市不會做線上撤銷檢查）'}<br/>"
                          f"<b>已簽發</b> {len(self.reg.licenses)} 份，目前有效 {n_valid} 份")
        rows = list(reversed(self.reg.licenses))
        self.rows = rows
        self.table.setRowCount(len(rows))
        for i, l in enumerate(rows):
            st, color = status_of(l, today)
            vals = [st, l["license_id"], l["customer"], "任何電腦" if l["machine"] == "*" else l["machine"],
                    l.get("issued_at") or "", valid_until_text(l, today), l.get("reason") or "",
                    ("不限期" if not l["expires_on"] else "有期限") + ("・雲端" if l.get("cloud_blob") else "")]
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
        d = IssueDialog(self)
        if d.exec() != QDialog.Accepted:
            return
        customer = d.customer.text().strip()
        if not customer:
            QMessageBox.warning(self, "缺少資料", "請填寫客戶名稱")
            return
        machine = d.machine.text().strip() or "*"
        if machine == "*" and QMessageBox.question(
                self, "沒有綁定機器碼", "沒有填機器碼的授權，任何電腦都能使用（把資料庫複製到別台也能用）。\n"
                "正式授權建議一律綁定門市的機器碼。確定要簽發不綁定的授權？") != QMessageBox.Yes:
            return
        if machine != "*" and (len(machine) != 16 or any(c not in "0123456789abcdef" for c in machine.lower())):
            QMessageBox.warning(self, "機器碼不正確", "機器碼應為 16 碼（0-9、a-f），請從門市「系統管理 → 授權」複製")
            return
        reg = Registry(REG_PATH)
        blob, payload = issue_license(key, reg, customer, d.expires_on(), machine.lower())
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        default = OUT_DIR / f"{customer}_{payload['license_id']}.txt"
        Path(default).write_text(blob + "\n", encoding="utf-8")       # 一律留一份檔案（離線門市可用）
        head = (f"授權編號：{payload['license_id']}\n客戶：{customer}\n"
                f"維護到期：{payload['expires_on'] or '不限期（直到停止更新維護）'}\n"
                f"機器：{'任何電腦' if machine == '*' else machine}\n\n")
        if d.cloud.isChecked() and machine != "*":
            mark_cloud(key, reg, payload["license_id"])
            ok, msg = publish_cloud(key, reg)
            (QMessageBox.information if ok else QMessageBox.warning)(
                self, "已簽發", head + (f"✔ 已發布到 GitHub：{msg}\n門市連上網路後幾分鐘內會自動啟用，不必傳檔案。"
                                       if ok else f"✘ 發布到 GitHub 失敗：{msg}\n可以稍後按「發布選取的授權到 GitHub」，"
                                                  "或把授權檔交給門市匯入。")
                + f"\n\n授權檔（離線用）：{default}")
        else:
            QMessageBox.information(self, "已簽發", head + (
                "不綁機器碼的授權不能發布到 GitHub。\n" if d.cloud.isChecked() else "")
                + f"授權檔：{default}\n請交給門市，在「系統管理 → 授權 → 匯入授權檔」匯入。")
        self.refresh()

    def publish_selected(self):
        l = self.selected()
        key = self.key()
        if not l or key is None:
            return
        if l["machine"] == "*":
            QMessageBox.warning(self, "不能發布", "不綁機器碼的授權不能發布到 GitHub（公開清單裡任何人都拿得到）")
            return
        reg = Registry(REG_PATH)
        mark_cloud(key, reg, l["license_id"])
        ok, msg = publish_cloud(key, reg)
        (QMessageBox.information if ok else QMessageBox.warning)(
            self, "發布到 GitHub", (f"✔ {msg}\n{l['customer']} 的電腦連上網路後幾分鐘內會自動啟用。" if ok else f"✘ {msg}"))
        self.refresh()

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

    def root_reset(self):
        key = self.key()
        if key is None:
            return
        machine, ok = QInputDialog.getText(self, "最高管理員密碼重設檔",
                                           "門市的機器碼（門市登入畫面按「忘記最高管理員密碼？」會顯示）：")
        machine = machine.strip().lower()
        if not ok or not machine:
            return
        if len(machine) != 16:
            QMessageBox.warning(self, "機器碼不正確", "機器碼應為 16 碼")
            return
        blob, p = issue_root_reset(key, machine)
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        path, _ = QFileDialog.getSaveFileName(self, "儲存重設檔", str(OUT_DIR / f"root_reset_{machine}.txt"),
                                              "重設檔 (*.txt)")
        if path:
            Path(path).write_text(blob + "\n", encoding="utf-8")
            QMessageBox.information(self, "已產生重設檔", f"{path}\n機器 {machine}，有效到 {p['expires_at']}，只能用一次。\n"
                                                         "交給門市在登入畫面「忘記最高管理員密碼？」匯入。")

    def inspect(self):
        path, _ = QFileDialog.getOpenFileName(self, "選擇授權檔", str(OUT_DIR if OUT_DIR.exists() else Path.home()),
                                              "授權檔 (*.txt *.lic);;所有檔案 (*)")
        if not path:
            return
        from scs import license as lic
        blob = Path(path).read_text(encoding="utf-8").strip()
        key = self.key()
        pub = public_b64(key) if key else None
        payload = lic.parse_and_verify(blob, pub)
        if payload is None:
            try:
                body = json.loads(b64d(blob.split(".")[0]))
            except Exception:  # noqa: BLE001
                body = None
            QMessageBox.warning(self, "簽章不符", "這個檔案不是用你的私鑰簽發的，或內容被改過。"
                                + (f"\n\n檔案內容：{json.dumps(body, ensure_ascii=False)}" if body else ""))
            return
        reg = {l["license_id"]: l for l in Registry(REG_PATH).licenses}
        rec = reg.get(payload.get("license_id"))
        state = status_of(rec, date.today())[0] if rec else "（登記簿沒有這份）"
        QMessageBox.information(self, "授權檔內容",
                                f"授權編號：{payload.get('license_id')}\n客戶：{payload.get('customer')}\n"
                                f"機器：{'任何電腦' if payload.get('machine') == '*' else payload.get('machine')}\n"
                                f"簽發（激活）日：{payload.get('issued_at')}\n"
                                f"有效到：{payload.get('expires_on') or '不限期（直到撤銷）'}\n目前狀態：{state}")

    def open_dir(self):
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(OUT_DIR)))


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
