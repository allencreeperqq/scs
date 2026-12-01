"""設定頁：調整整體顯示（字體、日曆、顏色）與操作（自動登出、核對提醒）。管理員以上可修改。"""
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QCheckBox, QColorDialog, QComboBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel,
                               QPlainTextEdit, QPushButton, QScrollArea, QSpinBox, QVBoxLayout, QWidget)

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
        self.build()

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
        self.form_lay.addStretch()

        self.save_btn.setEnabled(self.editable)
        self.reset_btn.setEnabled(self.editable)

    def add(self, form, key, label, widget):
        widget.setEnabled(self.editable)
        form.addRow(label, widget)
        self.fields[key] = widget

    def values(self):
        out = {}
        for k, w in self.fields.items():
            if isinstance(w, QSpinBox):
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

    def refresh(self):
        pass
