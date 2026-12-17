"""設定頁：調整整體顯示（字體、日曆、顏色）與操作（自動登出、核對提醒）。管理員以上可修改。

最下面：程式更新（自動連上 GitHub 檢查，任何帳號都可以下載安裝、匯入更新包或回復）、關於（版本、授權使用契約）；
開發者停止更新維護後，頁面最下方會註明「開發者已經停止更新維護該系統」。
"""
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (QCheckBox, QColorDialog, QComboBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel,
                               QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSlider, QSpinBox, QVBoxLayout,
                               QWidget)

from scs.services import prefs as P
from ui import alerts


def combo(items, current):
    c = QComboBox()
    for text, val in items:
        c.addItem(text, val)
    c.setCurrentIndex(max(0, c.findData(current)))
    return c


def spin(lo, hi, value, suffix=""):
    s = QSpinBox()
    s.setRange(lo, hi)
    s.setValue(value)
    s.setSuffix(suffix)
    return s


class ColorButton(QPushButton):
    def __init__(self, color):
        super().__init__()
        self.setFixedWidth(90)
        self.clicked.connect(self.pick)
        self.set_color(color)

    def set_color(self, color):
        self.color = color
        self.setText(color)
        light = QColor(color).lightness() > 140
        self.setStyleSheet(f"QPushButton{{background:{color};color:{'#000' if light else '#fff'};}}")

    def pick(self):
        c = QColorDialog.getColor(QColor(self.color), self, "選擇顏色")
        if c.isValid():
            self.set_color(c.name())


class SettingsPage(QWidget):
    def __init__(self, conn, get_session):
        super().__init__()
        self.conn, self.get_session = conn, get_session
        outer = QVBoxLayout(self)
        h = QLabel("設定")
        h.setObjectName("h1")
        outer.addWidget(h)
        self.editable = get_session().can("display_settings")
        if not self.editable:
            n = QLabel("目前帳號只能檢視設定；需要管理員以上才能修改。")
            n.setStyleSheet("color:#d9822b;")
            outer.addWidget(n)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        self.form_lay = QVBoxLayout(body)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        row = QHBoxLayout()
        row.addStretch()
        self.reset_btn = QPushButton("還原預設值")
        self.reset_btn.clicked.connect(self.reset)
        self.save_btn = QPushButton("儲存並套用")
        self.save_btn.setProperty("kind", "primary")
        self.save_btn.clicked.connect(self.save)
        row.addWidget(self.reset_btn)
        row.addWidget(self.save_btn)
        outer.addLayout(row)
        self.ended_label = QLabel()
        self.ended_label.setStyleSheet("color:#c0392b;font-weight:bold;padding:6px 0;")
        self.ended_label.setWordWrap(True)
        outer.addWidget(self.ended_label)
        self.build()
        self.build_update()
        self.refresh()

    def group(self, title):
        g = QGroupBox(title)
        f = QFormLayout(g)
        self.form_lay.addWidget(g)
        return f

    def build(self):
        p = P.get_prefs(self.conn)
        self.fields = {}

        f = self.group("外觀")
        self.add(f, "theme", "主題", combo([("淺色", "light"), ("午夜模式（深色）", "dark")], p["theme"]))
        self.add(f, "font_size", "字體大小", spin(*P.RANGES["font_size"], p["font_size"], " px"))
        self.add(f, "nav_width", "左側選單寬度", spin(*P.RANGES["nav_width"], p["nav_width"], " px"))
        sl = QSlider(Qt.Horizontal)
        sl.setRange(*P.RANGES["side_transparency"])
        sl.setValue(p["side_transparency"])
        sl.setSingleStep(5)
        sl.setPageStep(10)
        self.side_value = QLabel(f"{p['side_transparency']} %")
        self.side_value.setMinimumWidth(48)
        sl.valueChanged.connect(self.preview_side)
        box = QHBoxLayout()
        box.addWidget(sl, 1)
        box.addWidget(self.side_value)
        sl.setEnabled(self.editable)
        f.addRow("左側選單透明度", box)
        self.fields["side_transparency"] = sl
        tip = QLabel("拖動滑桿可以馬上看到效果，按「儲存並套用」才會保存。Windows 10／11 會透出後面的桌面與視窗"
                     "（模糊處理）；0 % ＝不透明。遠端桌面或較舊的顯示卡可能沒有模糊效果，這時選單維持不透明。")
        tip.setObjectName("muted")
        tip.setWordWrap(True)
        f.addRow(tip)

        f = self.group("日曆")
        self.add(f, "default_view", "開啟時的檢視",
                 combo([("日", "day"), ("週", "week"), ("月", "month")], p["default_view"]))
        self.add(f, "week_days", "週檢視顯示", combo([("週一～週日（7 天）", 7), ("週一～週六（6 天）", 6)], p["week_days"]))
        self.add(f, "day_columns", "日檢視的欄位", combo([("依教室", "room"), ("依老師", "teacher")], p["day_columns"]))
        self.add(f, "chip_detail", "課堂方塊內容",
                 combo([("詳細（學生、課程、簽到、老師、教室）", "full"), ("簡潔（只有學生與課程）", "compact")],
                       p["chip_detail"]))
        self.add(f, "chip_overlap", "同時段多堂課：欄太窄時最多左右重疊",
                 spin(*P.RANGES["chip_overlap"], p["chip_overlap"], " %"))
        tb = QCheckBox("課堂方塊外框用老師的顏色（老師頁可設定每位老師的顏色）")
        tb.setChecked(bool(p["teacher_border"]))
        tb.setEnabled(self.editable)
        self.fields["teacher_border"] = tb
        f.addRow(tb)
        self.add(f, "week_row_height", "日／週檢視每個時段的最小高度",
                 spin(*P.RANGES["week_row_height"], p["week_row_height"], " px"))
        self.add(f, "month_row_height", "月檢視每週的高度", spin(*P.RANGES["month_row_height"], p["month_row_height"], " px"))
        self.add(f, "month_max_chips", "月檢視每天最多顯示", spin(*P.RANGES["month_max_chips"], p["month_max_chips"], " 堂"))
        tip = QLabel("日曆上的欄寬與列高也可以直接用滑鼠拖曳表頭的分隔線調整，會自動記住；"
                     "日曆上方的「重設欄寬」可恢復。")
        tip.setObjectName("muted")
        tip.setWordWrap(True)
        f.addRow(tip)

        f = self.group("課堂顏色（背景／文字）")
        self.colors = {}
        for k in P.STATUS_KEYS:
            bg, fg = p["color_" + k].split(",")
            b1, b2 = ColorButton(bg), ColorButton(fg)
            box = QHBoxLayout()
            box.addWidget(b1)
            box.addWidget(b2)
            box.addStretch()
            f.addRow(P.STATUS_NAMES[k], box)
            self.colors[k] = (b1, b2)
            for b in (b1, b2):
                b.setEnabled(self.editable)

        f = self.group("操作")
        self.add(f, "idle_logout_minutes", "閒置自動登出",
                 spin(*P.RANGES["idle_logout_minutes"], p["idle_logout_minutes"], " 分鐘"))
        f.addRow(QLabel("（0 = 不自動登出）"))
        self.add(f, "backup_keep", "每日自動備份保留", spin(*P.RANGES["backup_keep"], p["backup_keep"], " 份"))
        notice = QPlainTextEdit(p["new_student_notice"])
        notice.setFixedHeight(70)
        self.add(f, "new_student_notice", "新增學生時的提醒", notice)
        cb = QCheckBox("21:00 時自動跳出每日核對視窗")
        cb.setChecked(bool(p["review_popup"]))
        cb.setEnabled(self.editable)
        self.fields["review_popup"] = cb
        f.addRow(cb)

        self.save_btn.setEnabled(self.editable)
        self.reset_btn.setEnabled(self.editable)

    def add(self, form, key, label, widget):
        widget.setEnabled(self.editable)
        form.addRow(label, widget)
        self.fields[key] = widget

    def values(self):
        out = {}
        for k, w in self.fields.items():
            if isinstance(w, (QSpinBox, QSlider)):
                out[k] = w.value()
            elif isinstance(w, QComboBox):
                out[k] = w.currentData()
            elif isinstance(w, QCheckBox):
                out[k] = int(w.isChecked())
            elif isinstance(w, QPlainTextEdit):
                out[k] = w.toPlainText().strip()
        for k, (b1, b2) in self.colors.items():
            out["color_" + k] = f"{b1.color},{b2.color}"
        return out

    def preview_side(self, value):
        self.side_value.setText(f"{value} %")
        win = self.window()
        if hasattr(win, "apply_side_style"):
            win.apply_side_style(value)

    def hideEvent(self, ev):
        """離開設定頁：沒儲存的透明度預覽恢復成已儲存的值。"""
        win = self.window()
        if hasattr(win, "apply_side_style"):
            win.apply_side_style()
        super().hideEvent(ev)

    def apply(self):
        win = self.window()
        if hasattr(win, "apply_settings"):
            win.apply_settings()

    def save(self):
        ok, diff = alerts.run(self, P.save_prefs, self.conn, self.get_session(), self.values())
        if ok:
            alerts.info(self, "設定已儲存" if diff else "設定沒有變動")
            if diff:
                self.apply()

    def reset(self):
        if alerts.confirm(self, "還原預設值", "把所有顯示設定恢復成預設值？"):
            if alerts.run(self, P.reset_prefs, self.conn, self.get_session(), success="已還原預設值")[0]:
                self.apply()

    # ----- 程式更新、關於 -----
    def build_update(self):
        import scs
        g = QGroupBox("程式更新")
        v = QVBoxLayout(g)
        self.up_label = QLabel()
        self.up_label.setWordWrap(True)
        v.addWidget(self.up_label)
        row = QHBoxLayout()
        self.up_check = QPushButton("立即檢查更新")
        self.up_check.clicked.connect(self.check_update)
        self.up_install = QPushButton("下載並安裝更新")
        self.up_install.setProperty("kind", "primary")
        self.up_install.clicked.connect(self.download_update)
        self.up_setup = QPushButton("前往下載完整安裝檔")
        self.up_setup.clicked.connect(self.open_installer_page)
        self.up_file = QPushButton("匯入更新包檔案…")
        self.up_file.setToolTip("沒有網路時：把 SSMC-Update-版本.scsupd 帶到這台電腦再匯入")
        self.up_file.clicked.connect(self.import_update_file)
        self.up_back = QPushButton("回復到安裝時的版本")
        self.up_back.setToolTip("更新後不穩定時使用：移除所有更新包，資料庫不受影響")
        self.up_back.clicked.connect(self.rollback_update)
        for b in (self.up_check, self.up_install, self.up_setup, self.up_file, self.up_back):
            row.addWidget(b)
        row.addStretch()
        v.addLayout(row)
        self.up_bar = QProgressBar()
        self.up_bar.hide()
        v.addWidget(self.up_bar)
        note = QLabel("程式會自動連上 GitHub 檢查是否有新版本（只下載更新資訊，不會上傳任何資料）。"
                      "更新包有開發端簽章，安裝前會先驗證並自動備份資料庫。任何帳號都可以更新或回復，"
                      "每次都會記錄是誰操作的。")
        note.setObjectName("muted")
        note.setWordWrap(True)
        v.addWidget(note)
        self.form_lay.addWidget(g)

        g = QGroupBox("關於")
        v = QVBoxLayout(g)
        v.addWidget(QLabel(f"{scs.APP_NAME}　版本 {scs.__version__}"))
        dev = QLabel(scs.developer_html())
        dev.setOpenExternalLinks(True)
        v.addWidget(dev)
        self.agree_label = QLabel()
        v.addWidget(self.agree_label)
        row = QHBoxLayout()
        b = QPushButton("查看授權使用契約")
        b.clicked.connect(self.show_agreement)
        row.addWidget(b)
        row.addStretch()
        v.addLayout(row)
        self.form_lay.addWidget(g)
        self.form_lay.addStretch()
        self.up_feed = None

    def checker(self):
        return getattr(self.window(), "updates", None)

    def refresh(self):
        import scs
        from scs import agreement, guard, license as lic, update_feed, updater
        st = guard.status(self.conn).license
        self.ended_label.setText(lic.ENDED_MESSAGE if st.ended else "")
        self.ended_label.setVisible(st.ended)
        rec = agreement.accepted(self.conn)
        self.agree_label.setText(f"授權使用契約：{rec['by']} 於 {rec['at'][:16]} 同意（{rec['version']} 版）"
                                 if rec else "授權使用契約：最高管理員尚未同意目前版本")
        u = update_feed.status(self.conn, scs.__version__, updater.runtime_version(), st.ok)
        self.up_feed = u["feed"]
        s = self.get_session()
        logged_in = s is not None
        busy = self.checker() is not None and self.checker().dl is not None
        lines = [f"目前版本：<b>{scs.__version__}</b>"]
        if u["state"] == "ended":
            lines.append(f"<span style='color:#c0392b'><b>{lic.ENDED_NOTICE}</b>，不再提供程式更新（本軟體仍可正常使用）。</span>"
                         if st.ended else f"<span style='color:#c0392b'>{st.message}，需要有效的授權才能更新。</span>")
        elif u["state"] == "unknown":
            lines.append("還沒有取得更新資訊" + (f"（{u['error']}）" if u["error"] else "，請確認網路後按「立即檢查更新」"))
        else:
            f = u["feed"]
            lines.append(f"最新版本：<b>{f['version']}</b>（發布：{f['published_at'][:10]}）")
            if u["state"] == "current":
                lines.append("<span style='color:#1e8449'>已經是最新版本</span>")
            elif u["state"] == "available":
                lines.append("<span style='color:#d9822b'><b>有新版本可以更新</b></span>")
            else:
                lines.append("<span style='color:#d9822b'><b>新版本需要重新安裝完整安裝檔</b></span>"
                             "（執行環境有更新，不能用更新包）。資料庫不會被刪除。")
            if f.get("notes") and u["state"] != "current":
                lines.append("更新內容：" + f["notes"].replace("\n", "<br/>"))
        if rec is None and u["state"] in ("available", "installer", "current"):
            lines.append("<span style='color:#d9822b'>最高管理員尚未同意目前版本的授權使用契約，同意之前不能安裝程式更新。</span>")
        if u["checked_at"]:
            lines.append(f"<span style='color:gray'>上次檢查：{u['checked_at'][:16]}</span>")
        self.up_label.setText("<br/>".join(lines))
        self.up_check.setEnabled(u["state"] != "ended" and not busy)
        self.up_install.setVisible(u["state"] == "available")
        self.up_install.setEnabled(logged_in and not busy)
        self.up_file.setEnabled(logged_in and not busy and u["state"] != "ended")
        self.up_back.setEnabled(logged_in and not busy)
        self.up_setup.setVisible(u["state"] == "installer")

    def check_update(self):
        c = self.checker()
        if c is None:
            alerts.error(self, "更新檢查還沒準備好，請稍後再試")
            return
        c.checked.connect(self._checked_once)
        if not c.check_now():
            c.checked.disconnect(self._checked_once)
            return
        self.up_check.setEnabled(False)
        self.up_check.setText("檢查中…")

    def _checked_once(self, ok, msg):
        c = self.checker()
        c.checked.disconnect(self._checked_once)
        self.up_check.setText("立即檢查更新")
        self.refresh()
        if ok:
            alerts.info(self, "已檢查更新")
        else:
            alerts.error(self, msg, "檢查更新失敗")

    def download_update(self):
        from ui import update_install
        c = self.checker()
        if c is None or self.up_feed is None:
            return
        if not update_install.can_install(self, self.conn, self.get_session()):
            return
        from ui.update_install import updates_home
        folder = updates_home() / "downloads"          # 程式自己的資料夾，不放共用暫存區
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / self.up_feed["package"]["name"]
        c.progress.connect(self._progress)
        c.downloaded.connect(self._downloaded)
        if not c.download(self.up_feed, str(dest)):
            return
        self.up_bar.setRange(0, 0)
        self.up_bar.show()
        self.up_install.setEnabled(False)
        self.up_install.setText("下載中…")

    def _progress(self, got, total):
        if total > 0:
            self.up_bar.setRange(0, total)
            self.up_bar.setValue(got)

    def _downloaded(self, path, err):
        from ui import update_install
        c = self.checker()
        c.progress.disconnect(self._progress)
        c.downloaded.disconnect(self._downloaded)
        self.up_bar.hide()
        self.up_install.setText("下載並安裝更新")
        if err:
            alerts.error(self, err, "下載更新失敗")
        else:
            try:
                update_install.install(self, self.conn, self.get_session(), path)
            finally:
                Path(path).unlink(missing_ok=True)
        self.refresh()

    def import_update_file(self):
        from PySide6.QtWidgets import QFileDialog
        from scs import updater
        from ui import update_install
        if not update_install.can_install(self, self.conn, self.get_session()):
            return
        path, _ = QFileDialog.getOpenFileName(self, "選擇更新包", str(Path.home() / "Downloads"),
                                              f"更新包 (*{updater.SUFFIX});;所有檔案 (*)")
        if path:
            update_install.install(self, self.conn, self.get_session(), path)
            self.refresh()

    def rollback_update(self):
        from ui import update_install
        update_install.rollback(self, self.conn, self.get_session())
        self.refresh()

    def open_installer_page(self):
        from scs import update_feed
        inst = (self.up_feed or {}).get("installer")
        QDesktopServices.openUrl(QUrl(inst["url"] if inst else update_feed.RELEASES_PAGE))

    def show_agreement(self):
        from scs import agreement
        from ui.agreement_dialog import AgreementDialog
        AgreementDialog(self, read_only=True, accepted_by=agreement.accepted(self.conn)).exec()
