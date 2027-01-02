"""日曆：日檢視（時段 × 教室／老師）、週檢視（時段 × 星期）與月檢視，可依老師、教室、樂器、學生篩選（需求 1）。

表頭的分隔線可以用滑鼠拖曳調整欄寬、列高，會記在資料庫（每種檢視各自記住）。
課堂方塊可以用滑鼠拖到別的格子調課：放開後跳出警告，必須輸入調課原因才會生效。
v1.1.5：拖曳時目標格子即時顯示「會調到哪裡」（綠色＝可以放、紅色＝不能放並寫原因），原本的方塊變淡，
拖到表格邊緣會自動捲動；不能放的格子放不下去，不用填完原因才發現衝突。
v1.1.9：方塊只用老師的顏色，上完課蓋灰色罩、請假打紅叉；今天的欄兩側畫藍線，目前時間畫紅線。
"""
import json
import sqlite3
from calendar import monthrange
from datetime import date, timedelta
from functools import lru_cache

from PySide6.QtCore import QEvent, QMimeData, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QDrag, QFont, QFontMetrics, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractButton, QAbstractItemView, QApplication, QButtonGroup, QComboBox,
                               QGraphicsOpacityEffect, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton,
                               QSizePolicy, QTableWidget, QVBoxLayout, QWidget)

from scs import clock
from scs.config import LESSON_MINUTES
from scs.db import get_setting, set_setting
from scs.services import lessons, people, prefs as prefs_svc, rentals as rentals_svc
from ui.lesson_dialog import LessonDialog
from ui.schedule_dialog import ScheduleDialog

WEEKDAYS = "一二三四五六日"
LESSON_MIME = "application/x-ssmc-lesson"


def lesson_state(r):
    if r["status"] == "scheduled" and (r["student_in"] or r["teacher_in"]):
        return "partial"
    return r["status"]


TODAY_BG = "#2f6fb0"
NOW_RED = "#ff3b30"


class TodayHeader(QHeaderView):
    """表頭：把「今天」那一格塗成藍底白字，一眼就找得到。"""

    def __init__(self, orientation, parent=None):
        super().__init__(orientation, parent)
        self.highlight = -1

    def paintSection(self, painter, rect, logical_index):
        super().paintSection(painter, rect, logical_index)
        if logical_index != self.highlight:
            return
        painter.save()
        painter.fillRect(rect.adjusted(0, 0, -1, -1), QColor(TODAY_BG))
        painter.setPen(QColor("white"))
        f = QFont(painter.font())
        f.setBold(True)
        painter.setFont(f)
        item = self.model().headerData(logical_index, self.orientation())
        painter.drawText(rect, Qt.AlignCenter, str(item or ""))
        painter.restore()


class Line(QWidget):
    """疊在日曆上的一條色線（今天的欄線、目前時間）。滑鼠會直接穿過去，不影響點擊與拖曳。"""

    def __init__(self, parent, color):
        super().__init__(parent)
        self.color = QColor(color)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.hide()

    def paintEvent(self, _ev):
        QPainter(self).fillRect(self.rect(), self.color)

    def place(self, x, y, w, h):
        self.setGeometry(round(x), round(y), round(w), round(h))
        self.show()
        self.raise_()


class StackCell(QWidget):
    """同一格有多堂課時「左右」排列，像 Google 日曆：

    ・欄夠寬（每堂都能有 min_w 寬）→ 並排、完全分開
    ・欄變窄 → 方塊開始左右重疊，越窄重疊越多，最多重疊 overlap_pct%
    ・滑鼠移到哪個方塊，那個方塊就浮到最上面，可以完整看到並點擊
    """

    def __init__(self, chips, overlap_pct, min_w=120):
        super().__init__()
        self.chips = chips
        self.overlap = overlap_pct / 100
        self.min_w = min_w
        for c in chips:
            c.setParent(self)
        self.chip_h = max(c.sizeHint().height() for c in chips)

    def needed_height(self):
        return self.chip_h + 4

    def layout_for(self, width):
        """回傳 (方塊寬度, 每個方塊往右移多少)。"""
        n = len(self.chips)
        if n == 1:
            return width, width
        ideal = width / n
        if ideal >= self.min_w:                     # 夠寬：並排不重疊
            return ideal, ideal
        cap = width / (1 + (n - 1) * (1 - self.overlap))    # 重疊不超過設定比例時的最小寬度
        cw = min(self.min_w, cap)
        return cw, (width - cw) / (n - 1)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        w = self.width() - 4
        cw, step = self.layout_for(w)
        for i, c in enumerate(self.chips):
            c.setGeometry(QRect(round(2 + i * step), 2, round(cw) - (1 if step >= cw else 0), self.chip_h))
        self.restack()

    def restack(self):
        for c in self.chips:
            c.raise_()


def color_icon(color):
    pm = QPixmap(12, 12)
    pm.fill(QColor(color))
    return QIcon(pm)


@lru_cache(maxsize=16)
def chip_font(px):
    f = QFont(QApplication.font())
    f.setPixelSize(px)
    return f, QFontMetrics(f).height()


def text_on(color):
    """底色上看得清楚的文字顏色（深底白字、淺底黑字）。"""
    c = QColor(color)
    return "#ffffff" if 0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue() < 150 else "#1d1d1f"


VEIL = QColor(120, 124, 132, 165)
CROSS = "#e0001b"


def blend(under, over):
    """半透明顏色疊上去之後看起來的顏色。"""
    a = over.alphaF()
    return QColor(*(round(u * (1 - a) + o * a) for u, o in zip(under.getRgb()[:3], over.getRgb()[:3])))


class Chip(QAbstractButton):
    """日曆上的方塊，自己畫底色與文字（v1.1.9：不再每個方塊各設一份樣式表，一週幾百個時快很多）。

    veil：蓋一層灰色半透明（課已經上完）；cross：紅色叉叉劃掉整個方塊（請假）；dashed：虛線框（練團室租借）。
    """
    PAD_X, PAD_Y = 6, 3

    def __init__(self, text, color, fg=None, font_px=12, veil=False, cross=False, dashed=False):
        super().__init__()
        self.setText(text)
        self.color = QColor(color)
        self.fg = QColor(fg or text_on(blend(self.color, VEIL) if veil else self.color))
        self.font_px, self.veil, self.cross, self.dashed = font_px, veil, cross, dashed
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def sizeHint(self):
        return QSize(90, chip_font(self.font_px)[1] * len(self.text().split("\n")) + 2 * self.PAD_Y)

    def minimumSizeHint(self):
        return QSize(20, self.sizeHint().height())

    def enterEvent(self, ev):
        if isinstance(self.parentWidget(), StackCell):        # 重疊時浮到最上面
            self.raise_()
        self.update()
        super().enterEvent(ev)

    def leaveEvent(self, ev):
        if isinstance(self.parentWidget(), StackCell):
            self.parentWidget().restack()
        self.update()
        super().leaveEvent(ev)

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        # 細白邊只是用來隔開重疊的方塊，不代表任何意思
        p.setPen(QPen(self.fg, 1, Qt.DashLine) if self.dashed else QPen(QColor(255, 255, 255, 170), 1))
        p.setBrush(self.color)
        p.drawRoundedRect(r, 5, 5)
        if self.veil:
            p.setPen(Qt.NoPen)
            p.setBrush(VEIL)
            p.drawRoundedRect(r, 5, 5)
        font, h = chip_font(self.font_px)
        p.setFont(font)
        p.setPen(self.fg)
        lines = self.text().split("\n")
        y = (self.height() - h * len(lines)) // 2
        for line in lines:
            p.drawText(QRect(self.PAD_X, y, self.width() - self.PAD_X - 2, h), Qt.AlignLeft | Qt.AlignVCenter, line)
            y += h
        if self.cross:
            a, b, c, d = r.topLeft(), r.bottomRight(), r.topRight(), r.bottomLeft()
            for pen in (QPen(QColor(255, 255, 255, 230), 5), QPen(QColor(CROSS), 2.6)):    # 白色襯底：紅底方塊上也看得到
                p.setPen(pen)
                p.drawLine(a, b)
                p.drawLine(c, d)
        if self.underMouse() and self.isEnabled():
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, 45))
            p.drawRoundedRect(r, 5, 5)


class LessonChip(Chip):
    """課堂方塊：底色＝老師的顏色。上完課蓋灰色罩、請假打紅叉。"""

    def __init__(self, r, compact=False, detail="full", font_px=12, color=None):
        st = lesson_state(r)
        marks = ("學✔" if r["student_in"] else "學☐") + ("師✔" if r["teacher_in"] else "師☐")
        course = people.course_code(r['instrument'], r['level']) or people.course_name(r['instrument'], r['level'])
        trial = "pay_kind" in r.keys() and r["pay_kind"] == "trial"
        name = ("【體驗】" if trial else "") + r["student"]        # v1.1.4：體驗課在日曆上標示，老師一看就知道
        special = {"leave": "請假", "absent": "缺席"}.get(st, "")
        if compact:
            text = f"{r['start_time']} {name}" + (f"（{special}）" if special else "")
        elif detail == "compact":
            text = f"{name}｜{course}" + (f"　{special}" if special else "")
        else:
            text = f"{name}｜{course}　{special or marks}\n{r['teacher']}・{r['room']}"
        super().__init__(text, color or people.teacher_color(r["teacher_id"]), font_px=font_px,
                         veil=st in ("completed", "absent"), cross=st == "leave")
        # 只有「已排定、雙方都還沒簽到」的課可以拖曳調課
        self.draggable = st == "scheduled"
        self.setToolTip(f"{r['lesson_date']} {r['start_time']}–{lessons.slot_end(r['start_time'])}\n"
                        + ("體驗課（1 堂）\n" if trial else "")
                        + f"{r['student']}／{r['teacher']}／{r['room']}\n"
                        f"簽到：{marks}　狀態：{lessons.STATUS_LABELS[r['status']]}"
                        + ("\n（可按住拖曳到其他格子調課）" if self.draggable else ""))
        self.lesson_id = r["id"]
        self._press = None
        self.on_drag_start = None     # 開始拖曳時呼叫（由日曆頁設定）：原本的方塊變淡
        self.on_drag_done = None      # 拖曳完全結束後呼叫（由日曆頁設定）

    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            self._press = ev.position().toPoint()
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev):
        if (self.draggable and self._press is not None and ev.buttons() & Qt.LeftButton
                and (ev.position().toPoint() - self._press).manhattanLength() >= QApplication.startDragDistance()):
            hot = self._press
            self._press = None
            self.setDown(False)                     # 拖曳不算「點擊」，不會打開課堂視窗
            drag = QDrag(self)
            mime = QMimeData()
            mime.setData(LESSON_MIME, str(self.lesson_id).encode())
            drag.setMimeData(mime)
            drag.setPixmap(drag_pixmap(self.grab()))
            drag.setHotSpot(hot)
            done = self.on_drag_done
            if self.on_drag_start:
                self.on_drag_start(self)
            drag.exec(Qt.MoveAction)                # 拖曳期間會停在這裡，放開滑鼠才往下走
            if done:
                done()
            return
        super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self, ev):
        self._press = None
        super().mouseReleaseEvent(ev)


def drag_pixmap(pm):
    """拖曳中跟著滑鼠的方塊：半透明，看得到底下的格子。"""
    out = QPixmap(pm.size())
    out.setDevicePixelRatio(pm.devicePixelRatio())
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setOpacity(0.8)
    p.drawPixmap(0, 0, pm)
    p.end()
    return out


class DropPreview(QLabel):
    """拖曳調課時蓋在目標格子上的預覽：綠色＝放開就調到這裡，紅色＝這裡不能放（寫出原因）。"""
    STYLES = {
        True: "background:rgba(52,199,89,0.88);color:white;border:2px dashed white;border-radius:8px;"
              "padding:3px 6px;font-weight:bold;",
        False: "background:rgba(255,59,48,0.88);color:white;border:2px dashed white;border-radius:8px;"
               "padding:3px 6px;font-weight:bold;",
    }

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setWordWrap(True)
        self.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.ok = None
        self.hide()

    MIN_W = 210

    def show_at(self, rect, ok, text, max_h=None):
        """蓋在目標格子上；格子太窄、太矮時預覽框會長大（文字完整顯示），靠右邊時往左移，不超出表格。"""
        if ok != self.ok:
            self.setStyleSheet(self.STYLES[ok])
            self.ok = ok
        self.setText(text)
        area = self.parentWidget().rect()
        w = min(max(rect.width() - 2, self.MIN_W), area.width())
        need = self.heightForWidth(w)
        h = max(need, min(rect.height() - 2, max_h or rect.height()))
        x = min(rect.x() + 1, area.right() - w)
        y = min(rect.y() + 1, area.bottom() - h)
        self.setGeometry(QRect(max(0, x), max(0, y), w, h))
        self.show()
        self.raise_()


RENTAL_COLORS = {None: ("#f3e8ff", "#5b2a86"), 1: ("#e6dcf5", "#3d1f63"), 0: ("#eeeeee", "#888888")}


class RentalChip(Chip):
    """練團室租借方塊（紫色）。多小時的租借在後面的時段顯示「（續）」。"""

    def __init__(self, x, first=True, compact=False, font_px=12):
        mark = {None: "", 1: "　✔有來", 0: "　✘沒來"}[x["attended"]]
        end = rentals_svc.end_time(x["start_time"], x["hours"])
        if compact:
            text = f"{x['start_time']} 🎸{x['renter_name']}"
        elif first:
            text = f"🎸 租借｜{x['renter_name']}{mark}\n{x['start_time']}–{end}・{x['room']}"
        else:
            text = f"🎸 {x['renter_name']}（續）"
        super().__init__(text, *RENTAL_COLORS[x["attended"]], font_px=font_px, dashed=True)
        self.setToolTip(f"練團室租借 {x['rental_date']} {x['start_time']}–{end}（{x['hours']} 小時）\n"
                        f"{x['renter_name']}　{x['renter_phone']}\n{x['room']}　"
                        f"{rentals_svc.ATTENDED_LABELS[x['attended']]}")
        self.rental_id = x["id"]


class CalendarPage(QWidget):
    changed = Signal()
    MODES = (("日", "day"), ("週", "week"), ("月", "month"))
    HINTS = {
        "day": "點課堂方塊可簽到／請假／調課；按住方塊拖到別格可直接調課（換時段、換教室，依老師檢視時可換老師）；"
               "雙擊空白格新增課堂，練團室欄則是新增租借。拖曳表頭分隔線可調整欄寬與列高。",
        "week": "點課堂方塊可簽到／請假／調課；按住方塊拖到別格可直接調課；雙擊空白格新增課堂；雙擊上方日期切到日檢視。"
                "拖曳表頭分隔線可調整欄寬與列高。",
        "month": "點課堂方塊可簽到／請假／調課；按住方塊拖到別天可調課（時段不變）；雙擊日期切到該天的日檢視。",
    }

    def __init__(self, conn, get_session):
        super().__init__()
        self.conn, self.get_session = conn, get_session
        self.prefs = prefs_svc.get_prefs(conn)
        self.anchor = clock.now().date()
        self.mode = self.prefs["default_view"]
        self.drawing = False
        self.pending_drop = None   # 拖曳調課：(課堂編號, 目標)
        self.drag_chip = None      # 正在拖曳的方塊（變淡）
        self.preview_cache = {}    # 拖曳中：目標 → 預覽結果（同一格不重複查資料庫）
        self.columns = []          # 日檢視目前的欄（教室或老師）
        self.layout_cache = {}     # 拖曳中先記在記憶體，停止拖曳 0.5 秒後才寫入資料庫
        self.save_timer = QTimer(self)
        self.save_timer.setSingleShot(True)
        self.save_timer.setInterval(500)
        self.save_timer.timeout.connect(self.flush_layout)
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
        self.mode_buttons = {}
        for text, m in self.MODES:
            b = QPushButton(text)
            b.setCheckable(True)
            b.clicked.connect(lambda _=False, m=m: self.set_mode(m))
            self.mode_group.addButton(b)
            self.mode_buttons[m] = b
            bar.addWidget(b)
        self.day_cols = QComboBox()
        self.day_cols.addItem("依教室", "room")
        self.day_cols.addItem("依老師", "teacher")
        self.day_cols.setCurrentIndex(max(0, self.day_cols.findData(self.prefs["day_columns"])))
        self.day_cols.currentIndexChanged.connect(self.refresh)
        self.day_cols.setToolTip("日檢視的欄位")
        bar.addWidget(self.day_cols)
        reset = QPushButton("重設欄寬")
        reset.setToolTip("恢復這個檢視的欄寬與列高")
        reset.clicked.connect(self.reset_layout)
        bar.addWidget(reset)
        add = QPushButton("＋ 新增課堂")
        add.setProperty("kind", "primary")
        add.clicked.connect(lambda: self.new_lesson())
        bar.addWidget(add)
        rent = QPushButton("＋ 團室租借")
        rent.setStyleSheet("QPushButton{background:#6b3fa0;color:white;border-color:#6b3fa0;}")
        rent.clicked.connect(lambda: self.new_rental(self.anchor if self.mode == "day" else None))
        bar.addWidget(rent)
        rlist = QPushButton("租借清單")
        rlist.setToolTip("查看、修改、取消租借，勾選是否有來練")
        rlist.clicked.connect(self.open_rental_list)
        bar.addWidget(rlist)
        lay.addLayout(bar)

        filt = QHBoxLayout()
        self.f_teacher, self.f_room, self.f_instr = QComboBox(), QComboBox(), QComboBox()
        self.f_student = QLineEdit()
        self.f_student.setPlaceholderText("學生姓名")
        for label, w in (("老師", self.f_teacher), ("教室", self.f_room), ("課程種類", self.f_instr),
                         ("學生", self.f_student)):
            filt.addWidget(QLabel(label))
            filt.addWidget(w)
        filt.addStretch()
        tip = QLabel("顏色＝老師")
        tip.setObjectName("muted")
        filt.addWidget(tip)
        for text, kw in (("已上完", {"veil": True}), ("請假", {"cross": True})):
            c = Chip("", people.TEACHER_PALETTE[2], **kw)
            c.setAttribute(Qt.WA_TransparentForMouseEvents)
            c.setFocusPolicy(Qt.NoFocus)
            c.setFixedSize(34, 20)
            filt.addWidget(c)
            filt.addWidget(QLabel(text))
        lay.addLayout(filt)
        self.search_timer = QTimer(self)                     # 停止打字 300 毫秒後才重畫（和學生頁一樣）
        self.search_timer.setSingleShot(True)
        self.search_timer.setInterval(300)
        self.search_timer.timeout.connect(self.refresh)
        self.f_student.textChanged.connect(self.search_timer.start)
        for w in (self.f_teacher, self.f_room, self.f_instr):
            w.currentIndexChanged.connect(self.refresh)

        self.table = QTableWidget()
        self.table.setHorizontalHeader(TodayHeader(Qt.Horizontal, self.table))
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.cellDoubleClicked.connect(self.cell_double_clicked)
        hh, vh = self.table.horizontalHeader(), self.table.verticalHeader()
        hh.setSectionResizeMode(QHeaderView.Interactive)     # 可拖曳欄寬
        vh.setSectionResizeMode(QHeaderView.Interactive)     # 可拖曳列高
        hh.setStretchLastSection(True)
        hh.setMinimumSectionSize(60)
        vh.setMinimumSectionSize(24)
        hh.sectionResized.connect(self.col_resized)
        vh.sectionResized.connect(self.row_resized)
        hh.sectionDoubleClicked.connect(self.header_double_clicked)
        self.table.viewport().setAcceptDrops(True)          # 拖曳課堂方塊調課
        self.table.viewport().installEventFilter(self)
        vp = self.table.viewport()
        self.today_lines = [Line(vp, TODAY_BG) for _ in range(4)]       # 左、右、上、下（上下只有月檢視用）
        self.now_line, self.now_bold = Line(vp, NOW_RED), Line(vp, NOW_RED)
        self.now_label = QLabel(self.table)                             # 目前時間，壓在左邊的時段欄上
        self.now_label.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.now_label.setAlignment(Qt.AlignCenter)
        self.now_label.setStyleSheet(f"background:{NOW_RED};color:white;border-radius:7px;font-weight:bold;"
                                     "font-size:11px;padding:0;")
        self.now_label.hide()
        for sig in (self.table.verticalScrollBar().valueChanged, self.table.horizontalScrollBar().valueChanged,
                    hh.sectionResized, vh.sectionResized):
            sig.connect(self.place_marks)
        self.drawn_on = None                    # 畫面是哪一天畫的：過了半夜要重畫「今天」
        self.now_timer = QTimer(self)           # 紅線每 20 秒往下移一點
        self.now_timer.setInterval(20_000)
        self.now_timer.timeout.connect(self.tick_now)
        self.now_timer.start()
        self.drop_preview = DropPreview(vp)
        lay.addWidget(self.table)
        self.hint = QLabel()
        self.hint.setObjectName("muted")
        lay.addWidget(self.hint)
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
        self.tcolors = people.teacher_colors(self.conn)
        for i in range(1, self.f_teacher.count()):          # 老師下拉選單前面顯示該老師的顏色
            self.f_teacher.setItemIcon(i, color_icon(self.tcolors.get(self.f_teacher.itemData(i), "#888")))
        fill(self.f_room, [(r["name"], r["id"]) for r in people.list_rooms(self.conn)])
        fill(self.f_instr, [(r["name"], r["id"]) for r in self.conn.execute("SELECT * FROM instruments ORDER BY id")])
        self.refresh()

    def query(self, start, end):
        rows = lessons.lessons_between(self.conn, start, end, teacher_id=self.f_teacher.currentData(),
                                       room_id=self.f_room.currentData(), instrument_id=self.f_instr.currentData())
        kw = self.f_student.text().strip()
        return [r for r in rows if kw in r["student"]] if kw else rows

    def show_rentals(self):
        """依老師／課程／學生篩選時不顯示租借。"""
        return not (self.f_teacher.currentData() or self.f_instr.currentData() or self.f_student.text().strip())

    def query_rentals(self, start, end):
        if not self.show_rentals():
            return []
        return rentals_svc.rentals_between(self.conn, start, end, room_id=self.f_room.currentData())

    def rental_cells(self, sl, start, end, col_of):
        """回傳 {(row, col): [("rental", 租借, 是否第一段)]}；col_of(租借) → 欄位（None 表示不顯示）。"""
        out = {}
        for x in self.query_rentals(start, end):
            col = col_of(x)
            if col is None or x["start_time"] not in sl:
                continue
            i = sl.index(x["start_time"])
            for k, s in enumerate(sl[i:i + x["hours"]]):
                out.setdefault((i + k, col), []).append(("rental", x, k == 0))
        return out

    # ----- 導覽 -----
    def set_mode(self, m, day=None):
        self.mode = m
        if day is not None:
            self.anchor = day
        self.refresh()

    def today(self):
        self.anchor = clock.now().date()
        self.refresh()

    def shift(self, n):
        if self.mode == "day":
            self.anchor += timedelta(days=n)
        elif self.mode == "week":
            self.anchor += timedelta(weeks=n)
        else:
            y, m = self.anchor.year, self.anchor.month + n
            y, m = y + (m - 1) // 12, (m - 1) % 12 + 1
            self.anchor = date(y, m, 1)
        self.refresh()

    def refresh(self):
        for m, b in self.mode_buttons.items():
            b.setChecked(m == self.mode)
        self.day_cols.setVisible(self.mode == "day")
        self.refresh_hint()
        self.drawing = True
        try:
            {"day": self.draw_day, "week": self.draw_week, "month": self.draw_month}[self.mode]()
            self.apply_layout()
        finally:
            self.drawing = False
        self.drawn_on = clock.now().date()
        self.place_marks()

    # ----- 今天的藍色標線、目前時間的紅線 -----
    def tick_now(self):
        if not self.isVisible():
            return
        if self.drawn_on != clock.now().date() and self.drag_chip is None:
            self.refresh()
        else:
            self.place_marks()

    def now_row(self, now):
        """目前時間落在哪一節：(列, 這一節過了幾成)；營業時段以外回傳 None。"""
        minutes = now.hour * 60 + now.minute + now.second / 60
        for i, s in enumerate(lessons.slots(self.conn)):
            start = int(s[:2]) * 60 + int(s[3:])
            if start <= minutes < start + LESSON_MINUTES:
                return i, (minutes - start) / LESSON_MINUTES
        return None

    def place_marks(self, *_):
        """今天那一欄（月檢視是那一格）兩側畫藍線；日、週檢視在目前時間畫紅線。捲動、調整欄寬時跟著移動。"""
        if self.drawing:
            return
        t, now = self.table, clock.now()
        today, vp = now.date(), t.viewport()
        for w in (*self.today_lines, self.now_line, self.now_bold, self.now_label):
            w.hide()
        col, row = None, None
        if self.mode == "week" and today in self.week_days():
            col = self.week_days().index(today)
        elif self.mode == "month":
            row, col = next((k for k, d in self.month_cells.items() if d == today), (None, None))
        x = w = 0
        if col is not None:
            x, w = t.columnViewportPosition(col), t.columnWidth(col)
            top, h = (0, min(vp.height(), t.verticalHeader().length())) if row is None else (
                t.rowViewportPosition(row), t.rowHeight(row))
            left, right, up, down = self.today_lines
            left.place(x - (1 if col else 0), top, 3, h)
            right.place(x + w - 3, top, 3, h)
            if row is not None:
                up.place(x, top, w, 3)
                down.place(x, top + h - 3, w, 3)
        if self.mode == "month" or (col is None if self.mode == "week" else self.anchor != today):
            return
        at = self.now_row(now)
        if at is None:
            return
        y = t.rowViewportPosition(at[0]) + t.rowHeight(at[0]) * at[1]
        if not 0 <= y <= vp.height():
            return
        if self.mode == "week":                         # 整排細線，今天那一欄加粗
            self.now_line.place(0, y, vp.width(), 1)
            self.now_bold.place(x, y - 1, w, 3)
        else:
            self.now_line.place(0, y - 1, vp.width(), 3)
        self.now_label.setText(f"{now:%H:%M}")
        self.now_label.setGeometry(vp.x() - 44, round(vp.y() + y - 8), 42, 16)
        self.now_label.show()
        self.now_label.raise_()

    # ----- 欄寬／列高（可拖曳並記住） -----
    def layout_key(self):
        return f"calendar.layout.{self.mode}" + (f".{self.day_cols.currentData()}" if self.mode == "day" else "")

    def load_layout(self):
        key = self.layout_key()
        if key not in self.layout_cache:
            try:
                self.layout_cache[key] = json.loads(get_setting(self.conn, key, "{}"))
            except ValueError:
                self.layout_cache[key] = {}
        return self.layout_cache[key]

    def save_layout(self, data):
        self.layout_cache[self.layout_key()] = data
        self.save_timer.start()

    def flush_layout(self):
        self.save_timer.stop()
        try:
            for key, data in self.layout_cache.items():
                set_setting(self.conn, key, json.dumps(data))
        except sqlite3.ProgrammingError:      # 資料庫已關閉（程式結束中）
            pass

    def hideEvent(self, ev):
        if self.save_timer.isActive():
            self.flush_layout()
        super().hideEvent(ev)

    def apply_layout(self):
        t = self.table
        saved = self.load_layout()
        self.fit_columns()
        rows = saved.get("rows", {})
        for r in range(t.rowCount()):
            if str(r) in rows:
                t.setRowHeight(r, rows[str(r)])

    def fit_columns(self):
        """沒拖曳過的欄平均分配剩下的寬度；拖曳過的欄維持記住的寬度。"""
        t = self.table
        cols = self.load_layout().get("cols", {})
        n = t.columnCount()
        avail = t.viewport().width() or 900
        fixed = sum(w for c, w in cols.items() if int(c) < n)
        free = [c for c in range(n) if str(c) not in cols]
        each = max(90, (avail - fixed) // max(1, len(free))) if free else 0
        was = self.drawing
        self.drawing = True
        for c in range(n):
            t.setColumnWidth(c, cols.get(str(c), each))
        self.drawing = was
        self.place_marks()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        QTimer.singleShot(0, self.fit_columns)

    def showEvent(self, ev):
        super().showEvent(ev)
        QTimer.singleShot(0, self.fit_columns)

    def col_resized(self, index, _old, new):
        if self.drawing or index == self.table.columnCount() - 1:   # 最後一欄自動填滿，不記錄
            return
        data = self.load_layout()
        data.setdefault("cols", {})[str(index)] = new
        self.save_layout(data)

    def row_resized(self, index, _old, new):
        if self.drawing:
            return
        data = self.load_layout()
        if self.mode == "month":      # 月檢視：拖一列，所有週一起變
            data["rows"] = {str(r): new for r in range(self.table.rowCount())}
            self.drawing = True
            for r in range(self.table.rowCount()):
                self.table.setRowHeight(r, new)
            self.drawing = False
        else:
            data.setdefault("rows", {})[str(index)] = new
        self.save_layout(data)

    def reset_layout(self):
        self.save_layout({})
        self.flush_layout()
        self.refresh()

    # ----- 共用：時段 × 欄 的格子 -----
    def chip(self, r, compact=False):
        c = LessonChip(r, compact, self.prefs["chip_detail"], max(10, self.prefs["font_size"] - 2),
                       self.tcolors.get(r["teacher_id"]))
        c.clicked.connect(lambda _=False, lid=r["id"]: self.open_lesson(lid))
        c.on_drag_start = self.start_drag
        c.on_drag_done = self.finish_drag
        return c

    def rental_chip(self, x, first=True, compact=False):
        c = RentalChip(x, first, compact, max(10, self.prefs["font_size"] - 2))
        c.clicked.connect(lambda _=False, rid=x["id"]: self.open_rental(rid))
        return c

    def fill_grid(self, sl, ncols, cells):
        """cells：{(row, col): [lesson 或 ("rental", 租借, 是否第一段), ...]}"""
        t = self.table
        per_chip = 46 if self.prefs["chip_detail"] == "full" else 30
        for ri in range(len(sl)):
            need = per_chip + 6
            for ci in range(ncols):
                rs = cells.get((ri, ci), [])
                if not rs:
                    continue
                chips = [self.rental_chip(r[1], r[2]) if isinstance(r, tuple) else self.chip(r) for r in rs]
                # 左右排列：欄寬夠就並排，欄窄就左右重疊（像 Google 日曆），不再往下堆、不佔上下空間
                w = StackCell(chips, self.prefs["chip_overlap"], max(90, self.prefs["font_size"] * 8))
                need = max(need, w.needed_height())
                t.setCellWidget(ri, ci, w)
            t.setRowHeight(ri, max(self.prefs["week_row_height"], need))

    # ----- 日檢視 -----
    def draw_day(self):
        d = self.anchor
        sl = lessons.slots(self.conn)
        by = self.day_cols.currentData()
        self.title.setText(f"{d.isoformat()}（{WEEKDAYS[d.weekday()]}）" + ("　今天" if d == clock.now().date() else ""))
        rows = self.query(d, d)
        if by == "room":
            cols = [(r["id"], r["name"]) for r in people.list_rooms(self.conn)
                    if self.f_room.currentData() in (None, r["id"])]
            key = "room_id"
        else:
            cols = [(t["id"], t["name"]) for t in people.list_teachers(self.conn)
                    if self.f_teacher.currentData() in (None, t["id"])]
            key = "teacher_id"
        known = {c[0] for c in cols}
        if by == "room":
            for r in self.query_rentals(d, d):      # 練團室有租借也要有欄
                if r["room_id"] not in known:
                    cols.append((r["room_id"], r["room"]))
                    known.add(r["room_id"])
        for r in rows:                  # 已封存的教室／老師仍有課時也要顯示
            if r[key] not in known:
                cols.append((r[key], r["room"] if by == "room" else r["teacher"]))
                known.add(r[key])
        self.columns = cols
        index = {cid: i for i, (cid, _) in enumerate(cols)}
        t = self.table
        t.clear()
        t.horizontalHeader().highlight = -1
        self.title.setStyleSheet(f"color:{TODAY_BG};" if d == clock.now().date() else "")
        t.setRowCount(len(sl))
        t.setColumnCount(max(1, len(cols)))
        t.setHorizontalHeaderLabels([name for _, name in cols] or ["（沒有教室）" if by == "room" else "（沒有老師）"])
        t.setVerticalHeaderLabels([f"{s}\n{lessons.slot_end(s)}" for s in sl])
        cells = {}
        for r in rows:
            if r["start_time"] in sl:
                cells.setdefault((sl.index(r["start_time"]), index[r[key]]), []).append(r)
        if by == "room":
            for k, v in self.rental_cells(sl, d, d, lambda x: index.get(x["room_id"])).items():
                cells.setdefault(k, []).extend(v)
        self.fill_grid(sl, len(cols), cells)

    # ----- 週檢視 -----
    def week_days(self):
        mon = self.anchor - timedelta(days=self.anchor.weekday())
        return [mon + timedelta(days=i) for i in range(self.prefs["week_days"])]

    def draw_week(self):
        days = self.week_days()
        sl = lessons.slots(self.conn)
        self.title.setText(f"{days[0].isoformat()} ～ {days[-1].isoformat()}")
        self.title.setStyleSheet("")
        t = self.table
        t.clear()
        t.setRowCount(len(sl))
        t.setColumnCount(len(days))
        t.setHorizontalHeaderLabels([f"{d.month}/{d.day}（{WEEKDAYS[d.weekday()]}）" + ("　今天" if d == clock.now().date() else "")
                                     for d in days])
        t.horizontalHeader().highlight = days.index(clock.now().date()) if clock.now().date() in days else -1
        t.setVerticalHeaderLabels([f"{s}\n{lessons.slot_end(s)}" for s in sl])
        cells = {}
        for r in self.query(days[0], days[-1]):
            d = date.fromisoformat(r["lesson_date"])
            if r["start_time"] in sl and d in days:
                cells.setdefault((sl.index(r["start_time"]), days.index(d)), []).append(r)
        col_of = lambda x: days.index(date.fromisoformat(x["rental_date"])) if date.fromisoformat(x["rental_date"]) in days else None
        for k, v in self.rental_cells(sl, days[0], days[-1], col_of).items():
            cells.setdefault(k, []).extend(v)
        self.fill_grid(sl, len(days), cells)

    # ----- 月檢視 -----
    def draw_month(self):
        y, m = self.anchor.year, self.anchor.month
        first = date(y, m, 1)
        last = date(y, m, monthrange(y, m)[1])
        self.title.setText(f"{y} 年 {m} 月")
        self.title.setStyleSheet("")
        start = first - timedelta(days=first.weekday())
        weeks = ((last - start).days // 7) + 1
        by_day = {}
        for r in self.query(start, start + timedelta(days=weeks * 7 - 1)):
            by_day.setdefault(r["lesson_date"], []).append(r)
        rent_day = {}
        for x in self.query_rentals(start, start + timedelta(days=weeks * 7 - 1)):
            rent_day.setdefault(x["rental_date"], []).append(x)
        t = self.table
        t.clear()
        t.setRowCount(weeks)
        t.setColumnCount(7)
        t.setHorizontalHeaderLabels([f"週{w}" for w in WEEKDAYS])
        t.setVerticalHeaderLabels([""] * weeks)
        t.horizontalHeader().highlight = -1
        limit = self.prefs["month_max_chips"]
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
            if d == clock.now().date():      # 今天：日期列整條塗色
                head.setText(f"<b>{d.day}　今天</b>" + (f"　{len(rs)} 堂" if rs else ""))
                head.setStyleSheet(f"background:{TODAY_BG};color:white;padding:2px 4px;border-radius:3px;")
            v.addWidget(head)
            for r in rs[:limit]:
                v.addWidget(self.chip(r, compact=True))
            if len(rs) > limit:
                v.addWidget(QLabel(f"…還有 {len(rs) - limit} 堂（雙擊看當天）"))
            rent = rent_day.get(d.isoformat(), [])
            for x in rent[:2]:
                v.addWidget(self.rental_chip(x, compact=True))
            if len(rent) > 2:
                v.addWidget(QLabel(f"…還有 {len(rent) - 2} 筆租借"))
            v.addStretch()
            t.setCellWidget(i // 7, i % 7, w)
            self.month_cells[(i // 7, i % 7)] = d
        for r in range(weeks):
            t.setRowHeight(r, self.prefs["month_row_height"])

    # ----- 動作 -----
    def header_double_clicked(self, col):
        if self.mode == "week":
            self.set_mode("day", self.week_days()[col])

    def cell_double_clicked(self, row, col):
        sl = lessons.slots(self.conn)
        if self.mode == "month":
            self.set_mode("day", self.month_cells[(row, col)])
        elif self.mode == "week":
            self.new_lesson(self.week_days()[col], sl[row])
        else:
            room = None
            if self.day_cols.currentData() == "room" and col < len(self.columns):
                room = self.columns[col][0]
                kind = self.conn.execute("SELECT kind FROM rooms WHERE id = ?", (room,)).fetchone()
                if kind and kind[0] == "band":
                    self.new_rental(self.anchor, sl[row], room)
                    return
            self.new_lesson(self.anchor, sl[row], room)

    def new_lesson(self, day=None, slot=None, room_id=None):
        from ui import alerts
        from ui.dashboard import setup_missing
        missing = setup_missing(self.conn)
        if missing:
            alerts.error(self, "還不能排課，請先完成：\n" + "\n".join("・" + m for m in missing), "尚未完成基本設定")
            return
        d = ScheduleDialog(self.conn, self.get_session(), "new", day=day or (self.anchor if self.mode == "day" else None),
                           slot=slot, parent=self, room_id=room_id)
        if d.exec():
            self.refresh()
            self.changed.emit()

    def new_rental(self, day=None, slot=None, room_id=None):
        from ui.rentals_page import RentalDialog
        d = RentalDialog(self.conn, self.get_session(), day=day, slot=slot, room_id=room_id, parent=self)
        if d.exec() and d.changed:
            self.refresh()
            self.changed.emit()

    def open_rental_list(self):
        from ui.rentals_page import open_rentals_dialog
        open_rentals_dialog(self.conn, self.get_session, self, self.anchor)
        self.refresh()
        self.changed.emit()

    def open_rental(self, rental_id):
        from ui.rentals_page import open_rental
        if open_rental(self.conn, self.get_session(), rental_id, self):
            self.refresh()
            self.changed.emit()

    # ----- 拖曳調課 -----
    EDGE = 36          # 拖到距離邊緣這麼近時自動捲動

    def start_drag(self, chip):
        self.preview_cache = {}
        self.drag_chip = chip
        eff = QGraphicsOpacityEffect(chip)
        eff.setOpacity(0.3)                       # 原本的位置變淡，像手機拖曳 App 時留下的空位
        chip.setGraphicsEffect(eff)
        self.hint.setText("拖到要調去的格子：綠色＝放開就調到那裡，紅色＝那裡不能放")
        self.hint.setStyleSheet("color:#0a84ff;font-weight:bold;")

    def keep_room(self):
        return self.mode == "day" and self.day_cols.currentData() == "room"

    def preview(self, lesson_id, target):
        key = (lesson_id,) + tuple(target[k] for k in ("lesson_date", "start_time", "room_id", "teacher_id"))
        if key not in self.preview_cache:
            self.preview_cache[key] = lessons.preview_move(self.conn, lesson_id, target["lesson_date"],
                                                           target["start_time"], target["room_id"],
                                                           target["teacher_id"], keep_room=self.keep_room())
        return self.preview_cache[key]

    def autoscroll(self, pos):
        vp = self.table.viewport().rect()
        for bar, v, size in ((self.table.verticalScrollBar(), pos.y(), vp.height()),
                             (self.table.horizontalScrollBar(), pos.x(), vp.width())):
            if v < self.EDGE:
                bar.setValue(bar.value() - max(1, bar.singleStep() * 2))
            elif v > size - self.EDGE:
                bar.setValue(bar.value() + max(1, bar.singleStep() * 2))

    def preview_text(self, pv):
        if pv["reasons"]:
            return "✕ 不能放這裡\n" + pv["reasons"][0].split("：")[0]      # 細節放開後的視窗會列出
        t = pv["target"]
        d = date.fromisoformat(t["lesson_date"])
        room = self.conn.execute("SELECT name FROM rooms WHERE id = ?", (t["room_id"],)).fetchone()
        teacher = self.conn.execute("SELECT name FROM teachers WHERE id = ?", (t["teacher_id"],)).fetchone()
        text = (f"→ {d.month}/{d.day}（{WEEKDAYS[d.weekday()]}）{t['start_time']}–{lessons.slot_end(t['start_time'])}\n"
                f"{room[0] if room else '?'}・{teacher[0] if teacher else '?'}")
        return text + (f"\n{pv['note']}" if pv["note"] else "")

    def eventFilter(self, obj, ev):
        if obj is self.table.viewport() and ev.type() == QEvent.Resize:
            QTimer.singleShot(0, self.place_marks)
        if obj is self.table.viewport() and ev.type() in (QEvent.DragEnter, QEvent.DragMove, QEvent.Drop,
                                                           QEvent.DragLeave):
            if ev.type() == QEvent.DragLeave:
                self.drop_preview.hide()
                return True
            if not ev.mimeData().hasFormat(LESSON_MIME):
                return False
            lid = int(bytes(ev.mimeData().data(LESSON_MIME)).decode())
            pos = ev.position().toPoint()
            idx = self.table.indexAt(pos)
            target = self.drop_target(lid, idx.row(), idx.column()) if idx.isValid() else None
            pv = self.preview(lid, target) if target else None
            ok = pv is not None and not pv["reasons"]
            if ev.type() == QEvent.Drop:
                self.drop_preview.hide()
                if ok:
                    ev.acceptProposedAction()
                    self.pending_drop = (lid, pv["target"])   # 先記下，等拖曳完全結束（finish_drag）才跳視窗
                else:
                    ev.ignore()
                return True
            self.autoscroll(pos)
            if ev.type() == QEvent.DragEnter or ok:
                ev.acceptProposedAction()       # DragEnter 一定要接受，之後移動時才收得到 DragMove
            else:
                ev.ignore()                     # 紅色格子：游標顯示「不能放」
            if pv is None:
                self.drop_preview.hide()
                return True
            rect = self.table.visualRect(idx)
            self.drop_preview.show_at(rect, ok, self.preview_text(pv), 72 if self.mode == "month" else None)
            if ok:
                self.hint.setText(f"放開滑鼠 → 調到 {self.describe(pv['target'])}（放開後要填調課原因）")
            else:
                self.hint.setText("這裡不能放：" + "；".join(pv["reasons"]))
            return True
        return super().eventFilter(obj, ev)

    def finish_drag(self):
        """拖曳結束、系統放開滑鼠後才跳出原因視窗；在拖曳途中開視窗或重畫日曆，可能讓程式卡住。"""
        self.drop_preview.hide()
        if self.drag_chip is not None:
            try:
                self.drag_chip.setGraphicsEffect(None)
            except RuntimeError:                # 方塊已經被重畫掉
                pass
            self.drag_chip = None
        self.refresh_hint()
        if self.pending_drop:
            (lid, target), self.pending_drop = self.pending_drop, None
            QTimer.singleShot(0, lambda: self.move_lesson(lid, target))

    def describe(self, t):
        d = date.fromisoformat(t["lesson_date"])
        room = self.conn.execute("SELECT name FROM rooms WHERE id = ?", (t["room_id"],)).fetchone()
        teacher = self.conn.execute("SELECT name FROM teachers WHERE id = ?", (t["teacher_id"],)).fetchone()
        return (f"{d.month}/{d.day}（{WEEKDAYS[d.weekday()]}）{t['start_time']}–{lessons.slot_end(t['start_time'])}　"
                f"{room[0] if room else '?'}　{teacher[0] if teacher else '?'}")

    def drop_target(self, lesson_id, row, col):
        """放在 (row, col) 代表要調到哪裡：回傳 {lesson_date, start_time, room_id, teacher_id}；None = 沒變或放不了。"""
        les = self.conn.execute("SELECT * FROM lessons WHERE id = ?", (lesson_id,)).fetchone()
        if les is None or row < 0 or col < 0:
            return None
        sl = lessons.slots(self.conn)
        t = {"lesson_date": les["lesson_date"], "start_time": les["start_time"], "room_id": les["room_id"],
             "teacher_id": les["teacher_id"]}
        if self.mode == "month":
            d = self.month_cells.get((row, col))
            if d is None:
                return None
            t["lesson_date"] = d.isoformat()
        else:
            if row >= len(sl):
                return None
            t["start_time"] = sl[row]
            if self.mode == "week":
                days = self.week_days()
                if col >= len(days):
                    return None
                t["lesson_date"] = days[col].isoformat()
            else:
                t["lesson_date"] = self.anchor.isoformat()
                if col >= len(self.columns):
                    return None
                cid = self.columns[col][0]
                if self.day_cols.currentData() == "room":
                    t["room_id"] = cid
                else:
                    t["teacher_id"] = cid
        if all(t[k] == les[k] for k in t):
            return None
        return t

    def move_lesson(self, lesson_id, target):
        from scs.errors import ConflictError, SCSError
        from ui import alerts
        from ui.notify_dialog import NotifyDialog
        les = self.conn.execute("SELECT * FROM lessons WHERE id = ?", (lesson_id,)).fetchone()
        r = next((x for x in lessons.lessons_between(self.conn, les["lesson_date"], les["lesson_date"])
                  if x["id"] == lesson_id), None)
        if r is None:
            return
        pv = lessons.preview_move(self.conn, lesson_id, target["lesson_date"], target["start_time"],
                                  target["room_id"], target["teacher_id"], keep_room=self.keep_room())
        if pv["reasons"]:
            alerts.error(self, ConflictError(pv["reasons"]), "不能調到這裡")
            return
        target = pv["target"]
        note = f"\n※ {pv['note']}" if pv["note"] else ""
        course = people.course_name(r['instrument'], r['level'])
        before = self.describe({"lesson_date": les["lesson_date"], "start_time": les["start_time"],
                                "room_id": les["room_id"], "teacher_id": les["teacher_id"]})
        reason = alerts.ask_reason(self, "拖曳調課", f"確定要把 {r['student']}（{course}）調課嗎？",
                                   f"原本：{before}\n改到：{self.describe(target)}{note}\n"
                                   "調課後會提醒你通知學生與老師。")
        if reason is None:
            return
        session = self.get_session()
        try:
            lessons.reschedule_lesson(self.conn, session, lesson_id, target["lesson_date"], target["start_time"],
                                      target["room_id"], target["teacher_id"], reason=reason)
        except SCSError as e:
            alerts.error(self, e, "不能調到這裡")
            return
        alerts.info(self, "已調課")
        self.refresh()
        self.changed.emit()
        NotifyDialog(self.conn, session, lesson_id, self).exec()
        self.changed.emit()

    def refresh_hint(self):
        self.hint.setStyleSheet("")
        self.hint.setText(self.HINTS[self.mode])

    def open_lesson(self, lesson_id):
        d = LessonDialog(self.conn, self.get_session(), lesson_id, self)
        d.exec()
        if d.changed:
            self.refresh()
            self.changed.emit()
