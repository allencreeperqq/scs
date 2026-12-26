"""團室租借：登記、修改、取消練團室租借，並勾選租借者是否有來練。"""
from datetime import date, timedelta

from PySide6.QtCore import QDate, Qt, QTimer, Signal
from PySide6.QtWidgets import (QButtonGroup, QComboBox, QDateEdit, QFormLayout, QHBoxLayout, QInputDialog,
                               QLabel, QLineEdit, QPushButton, QRadioButton, QSpinBox, QTableWidgetItem, QVBoxLayout,
                               QWidget)

from scs import clock
from scs.services import lessons, people, rentals
from ui import alerts
from ui.people_pages import table
from ui.util import Dialog

ATT_COLORS = {None: "#fff1c9", 1: "#d6f2de", 0: "#fbdada"}


class RentalDialog(Dialog):
    """新增（rental=None）或檢視／修改一筆租借。"""

    def __init__(self, conn, session, rental=None, day=None, slot=None, room_id=None, parent=None):
        super().__init__(parent)
        self.conn, self.session, self.rental = conn, session, rental
        self.changed = False
        self.setWindowTitle("新增練團室租借" if rental is None else "練團室租借")
        self.setMinimumWidth(460)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.room = QComboBox()
        for r in people.list_rooms(conn, "band"):
            self.room.addItem(r["name"], r["id"])
        self.date = QDateEdit()
        self.date.setCalendarPopup(True)
        self.date.setDisplayFormat("yyyy-MM-dd")
        self.slot = QComboBox()
        self.slot.addItems(lessons.slots(conn))
        self.hours = QSpinBox()
        self.hours.setRange(1, 12)
        self.hours.setSuffix(" 小時")
        self.name, self.phone, self.note = QLineEdit(), QLineEdit(), QLineEdit()
        self.name.setPlaceholderText("例如：王大明（樂團名稱可寫在備註）")
        self.phone.setPlaceholderText("例如：0912-345-678")
        form.addRow("練團室", self.room)
        form.addRow("日期", self.date)
        form.addRow("開始時間", self.slot)
        form.addRow("租借時數", self.hours)
        form.addRow("租借者姓名", self.name)
        form.addRow("租借者電話", self.phone)
        form.addRow("備註", self.note)
        lay.addLayout(form)
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setStyleSheet("color:#c0392b;")
        lay.addWidget(self.info)

        r = rental
        d = clock.parse_date(r["rental_date"]) if r else (day or date.today())
        self.date.setDate(QDate(d.year, d.month, d.day))
        if r:
            self.room.setCurrentIndex(max(0, self.room.findData(r["room_id"])))
            self.slot.setCurrentText(r["start_time"])
            self.hours.setValue(r["hours"])
            self.name.setText(r["renter_name"])
            self.phone.setText(r["renter_phone"])
            self.note.setText(r["note"])
        else:
            if room_id is not None:
                self.room.setCurrentIndex(max(0, self.room.findData(room_id)))
            if slot:
                self.slot.setCurrentText(slot)
            self.hours.setValue(2)

        if r and r["status"] == "booked":
            box = QHBoxLayout()
            box.addWidget(QLabel("<b>是否有來練：</b>"))
            self.att = QButtonGroup(self)
            for text, val in (("✔ 有來練", 1), ("✘ 沒來", 0), ("尚未確認", None)):
                rb = QRadioButton(text)
                rb.setChecked(r["attended"] == val)
                rb.toggled.connect(lambda on, val=val: on and self.set_attended(val))
                self.att.addButton(rb)
                box.addWidget(rb)
            box.addStretch()
            lay.addLayout(box)
        elif r:
            lay.addWidget(QLabel(f"<span style='color:#888'>已取消：{r['cancel_reason'] or ''}</span>"))

        row = QHBoxLayout()
        if r and r["status"] == "booked":
            c = QPushButton("取消這筆租借")
            c.setProperty("kind", "danger")
            c.clicked.connect(self.cancel)
            row.addWidget(c)
        row.addStretch()
        close = QPushButton("關閉" if r else "取消")
        close.clicked.connect(self.reject)
        row.addWidget(close)
        others = [close] + ([c] if r and r["status"] == "booked" else [])
        if not r or r["status"] == "booked":
            ok = QPushButton("儲存修改" if r else "登記租借")
            ok.setProperty("kind", "primary")
            ok.clicked.connect(self.save)
            row.addWidget(ok)
            from ui.util import enter_confirms
            enter_confirms(ok, *others)
        else:
            for b in others:
                b.setAutoDefault(False)
        lay.addLayout(row)
        if self.room.count() == 0:
            self.info.setText("⚠ 還沒有練團室。請管理員以上到「系統管理 → 教室與時段」新增教室並設為「練團室」。")

    def values(self):
        return dict(room_id=self.room.currentData(), rental_date=self.date.date().toPython(),
                    start_time=self.slot.currentText(), hours=self.hours.value(),
                    renter_name=self.name.text(), renter_phone=self.phone.text(), note=self.note.text())

    def save(self):
        v = self.values()
        if v["room_id"] is None:
            alerts.error(self, self.info.text() or "請選擇練團室")
            return
        if self.rental is None:
            ok, _ = alerts.run(self, rentals.create_rental, self.conn, self.session, success="已登記租借", **v)
        else:
            ok, _ = alerts.run(self, rentals.update_rental, self.conn, self.session, self.rental["id"],
                               success="已更新租借", **v)
        if ok:
            self.changed = True
            self.accept()

    def set_attended(self, val):
        if alerts.run(self, rentals.set_attended, self.conn, self.session, self.rental["id"],
                      None if val is None else bool(val))[0]:
            self.changed = True

    def cancel(self):
        reason, ok = QInputDialog.getText(self, "取消租借", "取消原因（例如：租借者改期）：")
        if ok and alerts.run(self, rentals.cancel_rental, self.conn, self.session, self.rental["id"], reason,
                             success="已取消租借")[0]:
            self.changed = True
            self.accept()


def open_rental(conn, session, rental_id, parent):
    d = RentalDialog(conn, session, rentals.get_rental(conn, rental_id), parent=parent)
    d.exec()
    return d.changed


class RentalsPage(QWidget):
    changed = Signal()

    def __init__(self, conn, get_session):
        super().__init__()
        self.conn, self.get_session = conn, get_session
        self.anchor = date.today()
        lay = QVBoxLayout(self)
        bar = QHBoxLayout()
        h = QLabel("團室租借")
        h.setObjectName("h1")
        bar.addWidget(h)
        for text, fn in (("◀ 上週", lambda: self.shift(-1)), ("本週", self.this_week), ("下週 ▶", lambda: self.shift(1))):
            b = QPushButton(text)
            b.clicked.connect(fn)
            bar.addWidget(b)
        self.range_label = QLabel()
        bar.addWidget(self.range_label)
        bar.addStretch()
        self.show_cancelled = QComboBox()
        self.show_cancelled.addItems(["不顯示已取消", "顯示已取消"])
        self.show_cancelled.currentIndexChanged.connect(self.refresh)
        bar.addWidget(self.show_cancelled)
        add = QPushButton("＋ 新增租借")
        add.setProperty("kind", "primary")
        add.clicked.connect(self.add)
        bar.addWidget(add)
        lay.addLayout(bar)

        self.table = table(["有來練", "日期", "時段", "時數", "練團室", "租借者", "電話", "狀態", "備註", "登記人"])
        self.table.cellDoubleClicked.connect(lambda r, _c: self.open_row(r))
        self.table.itemChanged.connect(self.check_changed)
        lay.addWidget(self.table)
        row = QHBoxLayout()
        for text, fn in (("開啟／修改選取的租借", lambda: self.open_row(self.table.currentRow())),
                         ("標記選取的租借「沒來」", self.mark_no_show)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch()
        self.summary = QLabel()
        row.addWidget(self.summary)
        lay.addLayout(row)
        hint = QLabel("勾選第一欄「有來練」即記錄到場；租借者沒來請按「標記沒來」。雙擊一列可修改時間、取消租借。"
                      "練團室的時段也會顯示在日曆上，排課時不會排到已租出的時段。")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        self.refresh()

    def week(self):
        mon = self.anchor - timedelta(days=self.anchor.weekday())
        return mon, mon + timedelta(days=6)

    def shift(self, n):
        self.anchor += timedelta(weeks=n)
        self.refresh()

    def this_week(self):
        self.anchor = date.today()
        self.refresh()

    def refresh(self):
        start, end = self.week()
        self.range_label.setText(f"{start.isoformat()} ～ {end.isoformat()}")
        self.rows = rentals.rentals_between(self.conn, start, end,
                                           include_cancelled=self.show_cancelled.currentIndex() == 1)
        t = self.table
        t.blockSignals(True)
        t.setRowCount(len(self.rows))
        today = clock.now().date()
        for i, r in enumerate(self.rows):
            chk = QTableWidgetItem()
            if r["status"] == "booked" and clock.parse_date(r["rental_date"]) <= today:
                chk.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                chk.setCheckState(Qt.Checked if r["attended"] == 1 else Qt.Unchecked)
            else:
                chk.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            t.setItem(i, 0, chk)
            status = "已取消" if r["status"] == "cancelled" else rentals.ATTENDED_LABELS[r["attended"]]
            vals = [r["rental_date"], f"{r['start_time']}–{rentals.end_time(r['start_time'], r['hours'])}",
                    r["hours"], r["room"], r["renter_name"], r["renter_phone"], status,
                    r["cancel_reason"] or r["note"], r["created_name"]]
            for j, v in enumerate(vals, start=1):
                it = QTableWidgetItem(str(v or ""))
                if r["status"] == "booked":
                    it.setBackground(_color(r["attended"]))
                    it.setForeground(_color_text())
                t.setItem(i, j, it)
        t.blockSignals(False)
        booked = [r for r in self.rows if r["status"] == "booked"]
        self.summary.setText(f"本週 {len(booked)} 筆，共 {sum(r['hours'] for r in booked)} 小時；"
                             f"有來練 {sum(r['attended'] == 1 for r in booked)}、沒來 {sum(r['attended'] == 0 for r in booked)}")

    def check_changed(self, item):
        if item.column() != 0 or not 0 <= item.row() < len(self.rows):
            return
        r = self.rows[item.row()]
        want = True if item.checkState() == Qt.Checked else None
        alerts.run(self, rentals.set_attended, self.conn, self.get_session(), r["id"], want)
        QTimer.singleShot(0, self.refresh)      # 不在表格自己的訊號裡重建表格
        self.changed.emit()

    def mark_no_show(self):
        i = self.table.currentRow()
        if not 0 <= i < len(self.rows):
            alerts.error(self, "請先在表格中選取一筆租借")
            return
        r = self.rows[i]
        if alerts.confirm(self, "標記沒來", f"{r['rental_date']} {r['start_time']} {r['renter_name']} 沒有來練？"):
            alerts.run(self, rentals.set_attended, self.conn, self.get_session(), r["id"], False, success="已標記沒來")
            self.refresh()
            self.changed.emit()

    def add(self):
        d = RentalDialog(self.conn, self.get_session(), day=max(self.week()[0], date.today()), parent=self)
        if d.exec() and d.changed:
            self.refresh()
            self.changed.emit()

    def open_row(self, i):
        if 0 <= i < len(self.rows):
            if open_rental(self.conn, self.get_session(), self.rows[i]["id"], self):
                self.refresh()
                self.changed.emit()


def open_rentals_dialog(conn, get_session, parent=None, day=None):
    """團室租借清單（從日曆上方「租借清單」或首頁開啟）。"""
    dlg = Dialog(parent)
    dlg.setWindowTitle("團室租借清單")
    lay = QVBoxLayout(dlg)
    page = RentalsPage(conn, get_session)
    if day:
        page.anchor = day
        page.refresh()
    lay.addWidget(page)
    close = QPushButton("關閉")
    close.clicked.connect(dlg.accept)
    close.setAutoDefault(False)
    row = QHBoxLayout()
    row.addStretch()
    row.addWidget(close)
    lay.addLayout(row)
    dlg.resize(1100, 680)
    dlg.exec()
    return page


def _color_text():
    from PySide6.QtGui import QColor
    return QColor("#1f2933")


def _color(attended):
    from PySide6.QtGui import QColor
    return QColor(ATT_COLORS[attended])
