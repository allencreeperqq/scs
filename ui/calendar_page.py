"""日曆：週檢視（時段 × 星期）與月檢視，可依老師、教室、樂器、學生篩選（需求 1）。"""
from calendar import monthrange
from datetime import date, timedelta

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QComboBox, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from scs.services import lessons, people
from ui.lesson_dialog import LessonDialog
from ui.schedule_dialog import ScheduleDialog
from ui.style import LESSON_COLORS

WEEKDAYS = "一二三四五六日"


def lesson_state(r):
    if r["status"] == "scheduled" and (r["student_in"] or r["teacher_in"]):
        return "partial"
    return r["status"]


class LessonChip(QPushButton):
    def __init__(self, r, compact=False):
        st = lesson_state(r)
        marks = ("學✔" if r["student_in"] else "學☐") + ("師✔" if r["teacher_in"] else "師☐")
        text = (f"{r['start_time']} {r['student']}" if compact else
                f"{r['student']}｜{r['instrument']}{'一二三'[r['level'] - 1]}　{marks}\n{r['teacher']}・{r['room']}")
        super().__init__(text)
        bg, fg = LESSON_COLORS[st]
        self.setStyleSheet(f"QPushButton{{background:{bg};color:{fg};text-align:left;padding:3px 6px;"
                           f"border:1px solid {fg}55;border-radius:4px;font-size:12px;}}"
                           f"QPushButton:hover{{border:2px solid {fg};}}")
        self.setToolTip(f"{r['lesson_date']} {r['start_time']}–{lessons.slot_end(r['start_time'])}\n"
                        f"{r['student']}／{r['teacher']}／{r['room']}\n狀態：{lessons.STATUS_LABELS[r['status']]}")
        self.lesson_id = r["id"]


class CalendarPage(QWidget):
    changed = Signal()

    def __init__(self, conn, get_session):
        super().__init__()
        self.conn, self.get_session = conn, get_session
        self.anchor = date.today()
        self.mode = "week"
        lay = QVBoxLayout(self)

        bar = QHBoxLayout()
        for text, fn in (("◀", lambda: self.shift(-1)), ("今天", self.today), ("▶", lambda: self.shift(1))):
            b = QPushButton(text)
            b.clicked.connect(fn)
            bar.addWidget(b)
        self.title = QLabel()
        self.title.setObjectName("h1")
        bar.addWidget(self.title)
        bar.addStretch()
        self.mode_group = QButtonGroup(self)
        for text, m in (("週", "week"), ("月", "month")):
            b = QPushButton(text)
            b.setCheckable(True)
            b.setChecked(m == self.mode)
            b.clicked.connect(lambda _=False, m=m: self.set_mode(m))
            self.mode_group.addButton(b)
            bar.addWidget(b)
        add = QPushButton("＋ 新增課堂")
        add.setProperty("kind", "primary")
        add.clicked.connect(lambda: self.new_lesson())
        bar.addWidget(add)
        lay.addLayout(bar)

        filt = QHBoxLayout()
        self.f_teacher, self.f_room, self.f_instr = QComboBox(), QComboBox(), QComboBox()
        self.f_student = QLineEdit()
        self.f_student.setPlaceholderText("學生姓名")
        for label, w in (("老師", self.f_teacher), ("教室", self.f_room), ("課程種類", self.f_instr),
                         ("學生", self.f_student)):
            filt.addWidget(QLabel(label))
            filt.addWidget(w)
        legend = QLabel("　".join(f"<span style='background:{LESSON_COLORS[k][0]};color:{LESSON_COLORS[k][1]};"
                                  f"padding:2px 6px'>{v}</span>" for k, v in
                                  (("scheduled", "已排定"), ("partial", "一方已到"), ("completed", "已完成"),
                                   ("leave", "請假"), ("absent", "缺席"))))
        filt.addStretch()
        filt.addWidget(legend)
        lay.addLayout(filt)
        self.f_student.textChanged.connect(self.refresh)
        for w in (self.f_teacher, self.f_room, self.f_instr):
            w.currentIndexChanged.connect(self.refresh)

        self.table = QTableWidget()
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.cellDoubleClicked.connect(self.cell_double_clicked)
        lay.addWidget(self.table)
        hint = QLabel("點課堂方塊可簽到／請假／調課；週檢視雙擊空白格可在該時段新增課堂；月檢視雙擊日期切到該週。")
        hint.setObjectName("muted")
        lay.addWidget(hint)
        self.reload_filters()

    # ----- 篩選 -----
    def reload_filters(self):
        def fill(combo, items):
            cur = combo.currentData()
            combo.blockSignals(True)
            combo.clear()
            combo.addItem("全部", None)
            for text, val in items:
                combo.addItem(text, val)
            combo.setCurrentIndex(max(0, combo.findData(cur)))
            combo.blockSignals(False)
        fill(self.f_teacher, [(t["name"], t["id"]) for t in people.list_teachers(self.conn)])
        fill(self.f_room, [(r["name"], r["id"]) for r in people.list_rooms(self.conn)])
        fill(self.f_instr, [(r["name"], r["id"]) for r in self.conn.execute("SELECT * FROM instruments ORDER BY id")])
        self.refresh()

    def query(self, start, end):
        rows = lessons.lessons_between(self.conn, start, end, teacher_id=self.f_teacher.currentData(),
                                       room_id=self.f_room.currentData(), instrument_id=self.f_instr.currentData())
        kw = self.f_student.text().strip()
        return [r for r in rows if kw in r["student"]] if kw else rows

    # ----- 導覽 -----
    def set_mode(self, m):
        self.mode = m
        self.refresh()

    def today(self):
        self.anchor = date.today()
        self.refresh()

    def shift(self, n):
        if self.mode == "week":
            self.anchor += timedelta(weeks=n)
        else:
            y, m = self.anchor.year, self.anchor.month + n
            y, m = y + (m - 1) // 12, (m - 1) % 12 + 1
            self.anchor = date(y, m, 1)
        self.refresh()

    def refresh(self):
        (self.draw_week if self.mode == "week" else self.draw_month)()

    # ----- 週檢視 -----
    def week_days(self):
        mon = self.anchor - timedelta(days=self.anchor.weekday())
        return [mon + timedelta(days=i) for i in range(7)]

    def draw_week(self):
        days = self.week_days()
        sl = lessons.slots(self.conn)
        self.title.setText(f"{days[0].isoformat()} ～ {days[-1].isoformat()}")
        t = self.table
        t.clear()
        t.setRowCount(len(sl))
        t.setColumnCount(7)
        t.setHorizontalHeaderLabels([f"{d.month}/{d.day}（{WEEKDAYS[i]}）" + ("　今天" if d == date.today() else "")
                                     for i, d in enumerate(days)])
        t.setVerticalHeaderLabels([f"{s}\n{lessons.slot_end(s)}" for s in sl])
        t.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        cells = {}
        for r in self.query(days[0], days[-1]):
            cells.setdefault((r["start_time"], r["lesson_date"]), []).append(r)
        for ri, s in enumerate(sl):
            most = 1
            for ci, d in enumerate(days):
                rs = cells.get((s, d.isoformat()), [])
                if not rs:
                    continue
                most = max(most, len(rs))
                w = QWidget()
                v = QVBoxLayout(w)
                v.setContentsMargins(2, 2, 2, 2)
                v.setSpacing(2)
                for r in rs:
                    chip = LessonChip(r)
                    chip.clicked.connect(lambda _=False, lid=r["id"]: self.open_lesson(lid))
                    v.addWidget(chip)
                t.setCellWidget(ri, ci, w)
            t.setRowHeight(ri, max(48, 46 * most + 6))

    # ----- 月檢視 -----
    def draw_month(self):
        y, m = self.anchor.year, self.anchor.month
        first = date(y, m, 1)
        last = date(y, m, monthrange(y, m)[1])
        self.title.setText(f"{y} 年 {m} 月")
        start = first - timedelta(days=first.weekday())
        weeks = ((last - start).days // 7) + 1
        by_day = {}
        for r in self.query(start, start + timedelta(days=weeks * 7 - 1)):
            by_day.setdefault(r["lesson_date"], []).append(r)
        t = self.table
        t.clear()
        t.setRowCount(weeks)
        t.setColumnCount(7)
        t.setHorizontalHeaderLabels([f"週{w}" for w in WEEKDAYS])
        t.setVerticalHeaderLabels([""] * weeks)
        t.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.month_cells = {}
        for i in range(weeks * 7):
            d = start + timedelta(days=i)
            rs = by_day.get(d.isoformat(), [])
            w = QWidget()
            v = QVBoxLayout(w)
            v.setContentsMargins(2, 2, 2, 2)
            v.setSpacing(1)
            head = QLabel(f"<b>{d.day}</b>" + (f"　<span style='color:#667'>{len(rs)} 堂</span>" if rs else ""))
            if d.month != m:
                head.setStyleSheet("color:#bbb;")
            if d == date.today():
                head.setText(f"<b style='color:#2f6fb0'>{d.day}　今天</b>" + (f"　{len(rs)} 堂" if rs else ""))
            v.addWidget(head)
            for r in rs[:4]:
                chip = LessonChip(r, compact=True)
                chip.clicked.connect(lambda _=False, lid=r["id"]: self.open_lesson(lid))
                v.addWidget(chip)
            if len(rs) > 4:
                v.addWidget(QLabel(f"…還有 {len(rs) - 4} 堂（雙擊看週檢視）"))
            v.addStretch()
            t.setCellWidget(i // 7, i % 7, w)
            self.month_cells[(i // 7, i % 7)] = d
        for r in range(weeks):
            t.setRowHeight(r, 150)

    # ----- 動作 -----
    def cell_double_clicked(self, row, col):
        if self.mode == "month":
            self.anchor = self.month_cells[(row, col)]
            self.mode = "week"
            for b in self.mode_group.buttons():
                b.setChecked(b.text() == "週")
            self.refresh()
        else:
            self.new_lesson(self.week_days()[col], lessons.slots(self.conn)[row])

    def new_lesson(self, day=None, slot=None):
        from ui import alerts
        from ui.dashboard import setup_missing
        missing = setup_missing(self.conn)
        if missing:
            alerts.error(self, "還不能排課，請先完成：\n" + "\n".join("・" + m for m in missing), "尚未完成基本設定")
            return
        d = ScheduleDialog(self.conn, self.get_session(), "new", day=day, slot=slot, parent=self)
        if d.exec():
            self.refresh()
            self.changed.emit()

    def open_lesson(self, lesson_id):
        d = LessonDialog(self.conn, self.get_session(), lesson_id, self)
        d.exec()
        if d.changed:
            self.refresh()
            self.changed.emit()
