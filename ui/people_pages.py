"""學生、老師建檔頁（需求 2、6a）。"""
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDateEdit, QDialog, QFormLayout, QFrame,
                               QGridLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QMenu,
                               QPushButton,
                               QSpinBox, QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from scs import clock
from scs.services import enrollments, payments, people
from ui import alerts
from ui.notify_dialog import mask
from ui.util import Dialog, clear_layout, enter_confirms


SEARCH_DELAY_MS = 300
STUDENT_LIST_LIMIT = 5000
STUDENT_PAGE = 300          # 一次先顯示幾位，捲到底再接著載入


def table(headers):
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setSelectionMode(QAbstractItemView.SingleSelection)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
    t.verticalHeader().setVisible(False)
    return t


def fixed_columns(t, samples):
    """短欄位固定成剛好放得下範例文字的寬度，剩下的空間給其他欄（姓名、課程…）。samples：{欄: 範例文字}"""
    hh, fm = t.horizontalHeader(), t.fontMetrics()
    hh.setMinimumSectionSize(30)
    for col, sample in samples.items():
        hh.setSectionResizeMode(col, QHeaderView.Fixed)
        hh.resizeSection(col, max(fm.horizontalAdvance(sample),
                                  fm.horizontalAdvance(t.horizontalHeaderItem(col).text())) + 16)


def fill(t, rows):
    t.setRowCount(len(rows))
    for i, r in enumerate(rows):
        for j, v in enumerate(r):
            t.setItem(i, j, QTableWidgetItem("" if v is None else str(v)))


class FormDialog(Dialog):
    def __init__(self, title, fields, parent=None):
        """fields: [(key, label, widget)]"""
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(420)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.w = {}
        for key, label, widget in fields:
            form.addRow(label, widget)
            self.w[key] = widget
        lay.addLayout(form)
        row = QHBoxLayout()
        row.addStretch()
        c, ok = QPushButton("取消"), QPushButton("確定")
        ok.setProperty("kind", "primary")
        c.clicked.connect(self.reject)
        ok.clicked.connect(self.accept)
        row.addWidget(c)
        row.addWidget(ok)
        lay.addLayout(row)
        enter_confirms(ok, c)     # Enter = 確定（之前 Enter 會按到「取消」）
        self.ok_button = ok

    def text(self, key):
        return self.w[key].text().strip()


def line(value=""):
    w = QLineEdit()
    w.setText(value or "")
    return w


class StudentsPage(QWidget):
    changed = Signal()

    def __init__(self, conn, get_session):
        super().__init__()
        self.conn, self.get_session = conn, get_session
        lay = QVBoxLayout(self)
        bar = QHBoxLayout()
        h = QLabel("學生")
        h.setObjectName("h1")
        bar.addWidget(h)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜尋姓名、電話後四碼或社團名稱")
        # v1.1.4：停止打字 300 毫秒後才查（原本每打一個字、輸入法每選一次字就重查全部學生）
        self.search_timer = QTimer(self)
        self.search_timer.setSingleShot(True)
        self.search_timer.setInterval(SEARCH_DELAY_MS)
        self.search_timer.timeout.connect(self.refresh)
        self.search.textChanged.connect(self.search_timer.start)
        bar.addWidget(self.search)
        self.status_filter = QComboBox()
        for text, val in (("全部學生", None), ("在學（不含休）", False), ("只看「休」", True)):
            self.status_filter.addItem(text, val)
        self.status_filter.currentIndexChanged.connect(self.refresh)
        bar.addWidget(self.status_filter)
        self.teacher_filter = QComboBox()                    # v1.1.8：直接看某位老師目前的學生
        self.teacher_filter.setMinimumWidth(130)
        self.load_teacher_filter()
        self.teacher_filter.currentIndexChanged.connect(self.refresh)
        bar.addWidget(self.teacher_filter)
        self.count = QLabel()
        bar.addWidget(self.count)
        bar.addStretch()
        add = QPushButton("＋ 新增學生")
        add.setProperty("kind", "primary")
        add.clicked.connect(self.add)
        bar.addWidget(add)
        lay.addLayout(bar)

        split = QSplitter(Qt.Horizontal)
        self.table = table(["姓名", "狀態", "年齡", "身分", "電話", "剩餘堂數", "最近到期日"])
        self.table.itemSelectionChanged.connect(self.show_detail)
        self.table.verticalScrollBar().valueChanged.connect(self.maybe_load_more)
        fixed_columns(self.table, {1: "狀態", 2: "年齡", 4: "0912-xxx-678", 5: "剩餘堂數", 6: "2027-01-11"})
        split.addWidget(self.table)
        self.detail = QFrame()
        self.detail.setObjectName("card")
        self.dl = QVBoxLayout(self.detail)
        split.addWidget(self.detail)
        split.setSizes([515, 625])
        lay.addWidget(split)
        self.refresh()

    def load_teacher_filter(self):
        """老師選單（含目前學生人數）；重新載入時保留原本選的老師。"""
        keep = self.teacher_filter.currentData()
        counts = people.teacher_student_counts(self.conn)
        self.teacher_filter.blockSignals(True)
        self.teacher_filter.clear()
        self.teacher_filter.addItem("全部老師", None)
        for t in people.list_teachers(self.conn):
            self.teacher_filter.addItem(f"{t['name']}（{counts.get(t['id'], 0)} 人）", t["id"])
        self.teacher_filter.setCurrentIndex(max(0, self.teacher_filter.findData(keep)))
        self.teacher_filter.blockSignals(False)

    def refresh(self):
        today = clock.now().date()
        chosen = self.current() if getattr(self, "rows", None) else None
        scroll = self.table.verticalScrollBar().value()
        self.load_teacher_filter()
        rows = people.search_students(self.conn, self.search.text().strip(), limit=STUDENT_LIST_LIMIT + 1,
                                      on_leave=self.status_filter.currentData(),
                                      teacher_id=self.teacher_filter.currentData())
        more = len(rows) > STUDENT_LIST_LIMIT
        self.rows = rows[:STUDENT_LIST_LIMIT]
        self.balances = payments.list_balances(self.conn, today)
        self.table.blockSignals(True)                    # 重新載入完才更新右邊，選取的學生保持不變
        self.table.setRowCount(0)
        self.load_more()
        at = next((i for i, s in enumerate(self.rows) if chosen and s["id"] == chosen["id"]), None)
        if at is not None:
            while self.table.rowCount() <= at:
                self.load_more()
            self.table.selectRow(at)
            self.table.verticalScrollBar().setValue(scroll)
        self.table.blockSignals(False)
        if more:      # 原本固定只列 2000 人又沒有提示，看起來像總數
            self.count.setText(f"只顯示前 {STUDENT_LIST_LIMIT} 人，請用搜尋縮小範圍")
            self.count.setStyleSheet("color:#d9822b;font-weight:bold;")
        else:
            self.count.setText(f"共 {len(self.rows)} 人")
            self.count.setStyleSheet("")
        self.show_detail()

    def maybe_load_more(self, value):
        if self.table.rowCount() < len(self.rows) and value >= self.table.verticalScrollBar().maximum() - 5:
            self.load_more()

    def load_more(self):
        """接著顯示下一批學生（v1.1.9：先顯示 300 位，捲到底再載入，人數多時打開較快）。"""
        today = clock.now().date()
        start = self.table.rowCount()
        batch = self.rows[start:start + STUDENT_PAGE]
        self.table.setUpdatesEnabled(False)
        self.table.setRowCount(start + len(batch))
        for i, s in enumerate(batch, start):
            left, until = self.balances.get(s["id"], (0, ""))
            for j, v in enumerate((s["name"], "休" if s["on_leave_at"] else "", people.age(s["birthday"], today) or "",
                                   people.student_kind_text(s), mask(s["phone"]), left, until)):
                self.table.setItem(i, j, QTableWidgetItem("" if v is None else str(v)))
            if s["on_leave_at"]:                     # 「休」標籤：灰底橘字
                it = self.table.item(i, 1)
                it.setForeground(QColor("#ffffff"))
                it.setBackground(QColor("#d9822b"))
                it.setTextAlignment(Qt.AlignCenter)
        self.table.setUpdatesEnabled(True)

    def current(self):
        r = self.table.currentRow()
        return self.rows[r] if 0 <= r < len(self.rows) else None

    def _clear(self):
        clear_layout(self.dl)

    def show_detail(self):
        self._clear()
        s = self.current()
        if s is None:
            self.dl.addWidget(QLabel("請在左側選擇學生"))
            self.dl.addStretch()
            return
        today = clock.now().date()
        sm = payments.student_summary(self.conn, s["id"], today)
        h = QLabel(s["name"] + ("　<span style='background:#d9822b;color:white;padding:2px 8px;"
                                "border-radius:4px;'>休</span>" if s["on_leave_at"] else ""))
        h.setObjectName("h1")
        self.dl.addWidget(h)
        if s["on_leave_at"]:
            lv = QLabel(f"自 {s['on_leave_at'][:10]} 起「休」：{s['on_leave_reason'] or ''}。"
                        "資料保留，但不能排課，報表的學生堂數也不會列出。")
            lv.setWordWrap(True)
            lv.setStyleSheet("color:#d9822b;")
            self.dl.addWidget(lv)
        info = QLabel(f"生日：{s['birthday'] or '—（請補填）'}（{people.age(s['birthday'], today) or '—'} 歲）　"
                      f"性別：{people.GENDERS.get(s['gender'], '—')}　身分：{people.student_kind_text(s)}\n"
                      f"電話：{s['phone'] or '—'}　聯絡方式：{s['contact'] or '—'}　監護人：{s['guardian'] or '—'}\n"
                      f"備註：{s['note'] or '—'}")
        info.setWordWrap(True)
        self.dl.addWidget(info)
        g = QGridLayout()
        for i, (k, v) in enumerate((("已繳堂數", sm["paid_lessons"]), ("已完成", sm["completed"]),
                                    ("缺席扣堂", sm["absent"]), ("已作廢", sm["forfeited"]),
                                    ("剩餘堂數", sm["remaining"]), ("已排未上", sm["scheduled"]))):
            lab = QLabel(f"<div style='font-size:22px;font-weight:bold'>{v}</div><div style='color:#667'>{k}</div>")
            lab.setAlignment(Qt.AlignCenter)
            g.addWidget(lab, 0, i)
        self.dl.addLayout(g)
        self.dl.addWidget(QLabel(f"最近到期日：{sm['next_expiry'] or '—'}"))

        self.dl.addWidget(QLabel("<b>報名課程與繳費</b>　<span style='color:#667'>點一下課程可以編輯或刪除</span>"))
        ens = people.list_enrollments(self.conn, student_id=s["id"])
        et = table(["課程", "老師", "繳費日", "期數／種類", "金額", "剩餘", "到期日"])
        fixed_columns(et, {1: "王小明明", 2: "2027-01-11", 3: "期數／種類", 4: "19,200", 5: "剩餘", 6: "2027-01-11"})
        rows = []
        self.pay_ids = []
        self.row_enrollments = []
        refunding = {r[0] for r in self.conn.execute("SELECT payment_id FROM refund_requests WHERE status = 'pending'")}
        bals = {b.payment_id: b for _, b in payments.balances(self.conn, today, "e.student_id = ?", (s["id"],))}
        pays = {p["id"]: p for p in self.conn.execute(
            "SELECT p.* FROM payments p JOIN enrollments e ON e.id = p.enrollment_id WHERE e.student_id = ?",
            (s["id"],))}
        for e in ens:
            for pid in payments.enrollment_payments(self.conn, e["id"], include_voided=True):
                p = pays[pid]
                b = bals[pid]
                state = ("已沖銷" if p["voided_at"] else "已退款" if p["refunded_at"] else
                         "退款中" if pid in refunding else "已到期" if b.expired else b.remaining)
                rows.append([people.course_name(e['instrument'], e['level']), e["teacher"], p["paid_on"],
                             payments.describe(p), f"{p['amount']:,}", state, b.valid_until.isoformat()])
                self.pay_ids.append(pid)
                self.row_enrollments.append(e)
            if not payments.enrollment_payments(self.conn, e["id"]):
                rows.append([people.course_name(e['instrument'], e['level']), e["teacher"], "尚未繳費", "", "", "", ""])
                self.pay_ids.append(None)
                self.row_enrollments.append(e)
        fill(et, rows)
        self.pay_table = et
        et.setCursor(Qt.PointingHandCursor)
        et.cellClicked.connect(self.open_row_menu)
        self.dl.addWidget(et)

        # v1.1.8：最常用的三個放第一排，其他縮短放第二排（完整說明在滑鼠提示）
        can = self.get_session().can
        top = QHBoxLayout()
        for text, fn, kind in (("繳費", self.pay, "primary"), ("編輯資料", self.edit, None),
                               ("報名課程", self.enroll, None)):
            b = QPushButton(text)
            if kind:
                b.setProperty("kind", kind)
            b.setMinimumHeight(40)
            b.clicked.connect(fn)
            top.addWidget(b, 1)
        self.dl.addLayout(top)
        more = QHBoxLayout()
        items = [("延長", self.request_extension, "", "學生因特殊原因無法在期限內上完：選取一筆繳費後申請，需管理員以上核准，可重複申請")]
        if can("payment_void"):
            items.append(("沖銷", self.void_payment, "", "繳費輸入錯誤時使用：選取一筆繳費（管理員以上，需重新輸入密碼），紀錄保留並列入月報"))
        if can("data_migration"):
            items.append(("移植", self.migrate, "color:#c0392b;",
                          "資料移植：只在導入系統、從舊系統搬剩餘堂數時使用（任何帳號，填原因即可，列入月報）"))
        items.append(("復課", self.resume, "", "取消「休」，恢復上課") if s["on_leave_at"] else
                     ("設為休", self.set_on_leave, "", "長期不來上課：資料保留，但不能排課、不列入報表"))
        for text, fn, css, tip in items:
            b = QPushButton(text)
            b.setToolTip(tip)
            b.setStyleSheet(css)
            b.clicked.connect(fn)
            more.addWidget(b)
        more.addStretch()
        b = QPushButton("刪除學生")
        b.setProperty("kind", "danger")
        b.clicked.connect(self.archive)
        more.addWidget(b)
        self.dl.addLayout(more)

    # ----- 點選報名課程：編輯、刪除／退款（v1.1.8） -----
    def row_menu(self, row):
        """某一列報名／繳費可以做的事。沒繳費：編輯、刪除；已繳費：編輯、申請退款（最高管理員核准）。"""
        e, pid = self.row_enrollments[row], self.pay_ids[row]
        m = QMenu(self)
        m.addAction("編輯報名（課程、老師）…", lambda: self.edit_enrollment(e))
        if not enrollments.is_paid(self.conn, e["id"]):
            m.addAction("刪除這個報名…", lambda: self.delete_enrollment(e))
            return m
        p = self.conn.execute("SELECT voided_at, refunded_at FROM payments WHERE id = ?", (pid,)).fetchone()
        waiting = self.conn.execute("SELECT 1 FROM refund_requests WHERE payment_id = ? AND status = 'pending'",
                                    (pid,)).fetchone()
        if waiting:
            m.addAction("退款申請等待最高管理員核准").setEnabled(False)
        elif not p["voided_at"] and not p["refunded_at"]:
            m.addAction("刪除報名（已繳費，申請退款）…", lambda: self.refund(e, pid))
        return m

    def open_row_menu(self, row, _col):
        from PySide6.QtGui import QCursor
        if 0 <= row < len(self.row_enrollments):
            self.menu = self.row_menu(row)
            self.menu.popup(QCursor.pos())

    def edit_enrollment(self, e):
        paid = enrollments.is_paid(self.conn, e["id"])
        d, course, teacher = self._enroll_form(f"編輯報名：{e['student']}", e)
        course.setEnabled(not paid)
        if paid:
            course.setToolTip("已經繳費，不能改課程；要換課程請先申請退款，再重新報名")
        if d.exec() != QDialog.Accepted:
            return
        if teacher.currentData() is None:
            alerts.error(self, "這個課程目前沒有老師可以教，請先到「老師」頁設定")
            return
        ok, future = alerts.run(self, enrollments.update_enrollment, self.conn, self.get_session(), e["id"],
                                course.currentData(), teacher.currentData())
        if ok:
            if future:
                alerts.notice(self, "已更新報名", f"還有 {future} 堂已排好的課不會自動換老師。",
                              "需要的話，請到日曆點那幾堂課逐一調整。")
            else:
                alerts.info(self, "沒有變動" if future is None else "已更新報名")
            self.refresh()
            self.changed.emit()

    def delete_enrollment(self, e):
        what = f"{people.course_name(e['instrument'], e['level'])}・{e['teacher']}"
        if alerts.confirm(self, "刪除報名", f"確定刪除「{e['student']}」報名的 {what}？", "這個報名還沒有繳費，刪除後可以重新報名。"):
            if alerts.run(self, enrollments.delete_enrollment, self.conn, self.get_session(), e["id"],
                          success="已刪除報名")[0]:
                self.refresh()
                self.changed.emit()

    def refund(self, e, pid):
        from ui.refund_dialog import ask_refund
        course = f"{e['student']}　{people.course_name(e['instrument'], e['level'])}・{e['teacher']}"
        if ask_refund(self, self.conn, self.get_session(), pid, course):
            self.refresh()
            self.changed.emit()

    def _student_form(self, title, s=None):
        """新增／編輯學生。v1.1.6：生日必填；性別；身分（一般學生／社團學生＋社團名稱／社會人士）。"""
        today = clock.now().date()
        # 直接打字最快；一開始是空白，沒填就不能按確定（不預先放日期，免得沒改就存成錯的生日）
        bd = line(s["birthday"] if s else "")
        bd.setPlaceholderText("例如 2012-05-01、20120501")
        bd_hint = QLabel()
        bd_hint.setMinimumWidth(90)
        box = QWidget()
        hl = QHBoxLayout(box)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.addWidget(bd, 1)
        hl.addWidget(bd_hint)
        keys = s.keys() if s is not None else []
        g = lambda k: s[k] if s and k in keys and s[k] is not None else ""
        gender = QComboBox()
        gender.addItem("（不填）", None)
        for k, v in people.GENDERS.items():
            gender.addItem(v, k)
        gender.setCurrentIndex(max(0, gender.findData(g("gender") or None)))
        kind = QComboBox()
        for k, v in people.STUDENT_TYPES.items():
            kind.addItem(v, k)
        kind.setCurrentIndex(max(0, kind.findData(g("student_type") or "general")))
        club = line(g("club_name"))
        club.setPlaceholderText("社團名稱，例如：建中吉他社")
        club.setEnabled(kind.currentData() == "club")
        kind.currentIndexChanged.connect(lambda _i: club.setEnabled(kind.currentData() == "club"))
        fields = [("name", "姓名 *", line(g("name"))), ("birthday", "生日 *", box), ("gender", "性別", gender),
                  ("kind", "身分", kind), ("club", "社團名稱（社團學生必填）", club),
                  ("phone", "電話", line(g("phone"))), ("contact", "LINE／其他聯絡", line(g("contact"))),
                  ("guardian", "監護人／緊急聯絡", line(g("guardian"))), ("note", "備註", line(g("note")))]
        told = None
        if s is None:            # 新增學生：提醒要告知學生的事項（文字可在「設定」修改）
            from scs.services.prefs import get_prefs
            notice = QLabel("📢 " + get_prefs(self.conn)["new_student_notice"])
            notice.setWordWrap(True)
            notice.setStyleSheet("background:#fff4d6;color:#6b4e00;border:1px solid #e0b84f;border-radius:4px;"
                                 "padding:8px;font-weight:bold;")
            told = QCheckBox("我已告知學生（必勾）")
            fields += [("notice", "提醒", notice), ("told", "", told)]
        d = FormDialog(title, fields, self)
        d.setMinimumWidth(560)
        if told is not None:                       # 提醒文字會換行：預留足夠高度，不要被切掉
            notice.setMinimumHeight(notice.heightForWidth(340))

        def check(*_):
            b = people.parse_birthday(bd.text(), today)
            if b:
                bd_hint.setText(f"{people.age(b, today)} 歲")
                bd_hint.setStyleSheet("")
            else:
                bd_hint.setText("⚠ 必填" if not bd.text().strip() else "⚠ 日期不對")
                bd_hint.setStyleSheet("color:#b35c00;")
            d.ok_button.setEnabled(bool(b) and (told is None or told.isChecked()))
        bd.textChanged.connect(check)
        if told is not None:
            told.toggled.connect(check)
        check()
        if d.exec() != QDialog.Accepted:
            return None
        return {"name": d.text("name"), "phone": d.text("phone"), "contact": d.text("contact"),
                "guardian": d.text("guardian"), "note": d.text("note"),
                "birthday": people.parse_birthday(bd.text(), today), "gender": gender.currentData(),
                "student_type": kind.currentData(), "club_name": club.text().strip()}

    def add(self):
        v = self._student_form("新增學生")
        if v and alerts.confirm(self, "新增學生", f"確定新增學生「{v['name']}」？"):
            if alerts.run(self, people.create_student, self.conn, self.get_session(), success="已新增學生", **v)[0]:
                self.refresh()

    def edit(self):
        s = self.current()
        v = self._student_form("編輯學生", s)
        if v and alerts.confirm(self, "修改學生資料", f"確定修改「{s['name']}」的資料？"):
            if alerts.run(self, people.update_student, self.conn, self.get_session(), s["id"], success="已更新", **v)[0]:
                self.refresh()

    def selected_payment(self, what):
        r = self.pay_table.currentRow()
        if not 0 <= r < len(self.pay_ids) or self.pay_ids[r] is None:
            alerts.error(self, f"請先在「報名課程與繳費」表格中選取要{what}的那一筆繳費")
            return None
        return self.pay_ids[r]

    def request_extension(self):
        pid = self.selected_payment("申請延長")
        if pid is not None:
            from ui.extension_dialog import ask_extension
            if ask_extension(self, self.conn, self.get_session(), pid):
                self.refresh()
                self.changed.emit()

    def void_payment(self):
        r = self.pay_table.currentRow()
        if not 0 <= r < len(self.pay_ids) or self.pay_ids[r] is None:
            alerts.error(self, "請先在「報名課程與繳費」表格中選取要沖銷的那一筆繳費")
            return
        pid = self.pay_ids[r]
        p = self.conn.execute("SELECT * FROM payments WHERE id = ?", (pid,)).fetchone()
        if p["refunded_at"]:
            alerts.error(self, "這筆繳費已經退款，不能沖銷")
            return
        if p["voided_at"]:
            alerts.error(self, "這筆繳費已經沖銷過了")
            return
        reason, ok = QInputDialog.getText(self, "沖銷繳費", "沖銷原因（例如：期數輸入錯誤，已重新登記）：")
        if not ok:
            return
        pw = alerts.confirm_critical(self, "沖銷繳費", f"沖銷 {p['paid_on']} 這筆 {payments.describe(p)}、NT${p['amount']:,} 的繳費？",
                                     "沖銷後這筆繳費不再計入堂數，紀錄會保留並列入月報摘要。")
        if pw is not None and alerts.run(self, payments.void_payment, self.conn, self.get_session(), pid, reason, pw,
                                         success="已沖銷")[0]:
            self.refresh()
            self.changed.emit()

    def set_on_leave(self):
        s = self.current()
        reason, ok = QInputDialog.getText(self, "設為「休」", f"{s['name']} 要長期不來上課的原因（例如：出國半年）：")
        if not ok:
            return
        future = self.conn.execute(
            "SELECT COUNT(*) FROM lessons l JOIN enrollments e ON e.id = l.enrollment_id "
            "WHERE e.student_id = ? AND l.status = 'scheduled' AND l.lesson_date >= ?",
            (s["id"], clock.now().date().isoformat())).fetchone()[0]
        detail = (f"還有 {future} 堂未上的課會一併取消（堂數保留、可日後復課再排；但繳費到期日不會延長）。\n"
                  if future else "") + "資料會保留，但不能排課，之後的報表學生堂數不會列出這位學生。"
        if alerts.confirm_important(self, "設為「休」", f"確定把「{s['name']}」設為「休」？", detail):
            if alerts.run(self, people.set_on_leave, self.conn, self.get_session(), s["id"], reason,
                          cancel_future=True, success="已設為「休」")[0]:
                self.refresh()
                self.changed.emit()

    def resume(self):
        s = self.current()
        if alerts.confirm(self, "復課", f"「{s['name']}」恢復上課（取消「休」）？之後就可以重新排課。"):
            if alerts.run(self, people.resume_student, self.conn, self.get_session(), s["id"], success="已復課")[0]:
                self.refresh()
                self.changed.emit()

    def _enroll_form(self, title, e=None):
        """課程＋老師的表單（老師跟著課程變）。e：編輯時帶入原本的報名。"""
        course, teacher = QComboBox(), QComboBox()
        for c in people.list_course_types(self.conn):
            course.addItem(people.course_name(c['instrument'], c['level']), c["id"])

        def load_teachers():
            teacher.clear()
            for t in people.teachers_for_course(self.conn, course.currentData()):
                teacher.addItem(t["name"], t["id"])
        course.currentIndexChanged.connect(load_teachers)
        if e is not None:
            course.setCurrentIndex(max(0, course.findData(e["course_type_id"])))
        load_teachers()
        if e is not None and teacher.findData(e["teacher_id"]) >= 0:
            teacher.setCurrentIndex(teacher.findData(e["teacher_id"]))
        return FormDialog(title, [("c", "課程", course), ("t", "老師", teacher)], self), course, teacher

    def enroll(self):
        s = self.current()
        d, course, teacher = self._enroll_form(f"{s['name']} 報名課程")
        if d.exec() == QDialog.Accepted:
            if teacher.currentData() is None:
                alerts.error(self, "這個課程目前沒有老師可以教，請先到「老師」頁設定")
                return
            if alerts.confirm(self, "報名課程", f"{s['name']} 報名 {course.currentText()}，老師 {teacher.currentText()}？"):
                if alerts.run(self, people.create_enrollment, self.conn, self.get_session(), s["id"],
                              course.currentData(), teacher.currentData(), success="已報名")[0]:
                    self.refresh()

    def pay(self):
        from datetime import timedelta
        from scs.config import TRIAL_DAYS
        s = self.current()
        ens = people.list_enrollments(self.conn, student_id=s["id"])
        if not ens:
            alerts.error(self, "請先為學生報名課程")
            return
        en = QComboBox()
        for e in ens:
            en.addItem(people.enrollment_label(e), e["id"])
        kind = QComboBox()
        kind.addItem("以期繳費（1 期 4 堂、30 天）", "periods")
        kind.addItem(f"體驗課（1 堂、{TRIAL_DAYS} 天內有效，每個課程一次）", "trial")
        periods = QSpinBox()
        periods.setRange(1, 6)
        periods.setSuffix(" 期")
        kind.currentIndexChanged.connect(lambda: periods.setEnabled(kind.currentData() == "periods"))
        amount = QSpinBox()
        amount.setRange(0, 1_000_000)
        amount.setSingleStep(100)
        amount.setPrefix("NT$ ")
        d = FormDialog("繳費", [("e", "課程", en), ("k", "種類", kind), ("p", "期數（最多 6 期）", periods),
                               ("a", "金額", amount)], self)
        if d.exec() != QDialog.Accepted:
            return
        if kind.currentData() == "trial":
            until = clock.now().date() + timedelta(days=TRIAL_DAYS)
            if alerts.confirm_important(self, "確認體驗課", f"{s['name']} 登記體驗課 1 堂",
                                        f"金額 NT$ {amount.value():,}\n到期日 {until.isoformat()}（今天起 {TRIAL_DAYS} 天）"):
                if alerts.run(self, payments.create_trial, self.conn, self.get_session(), en.currentData(),
                              amount.value(), success="已登記體驗課")[0]:
                    self.refresh()
            return
        n = periods.value()
        until = payments.base_valid_until(clock.now().date(), n)
        if alerts.confirm_important(self, "確認繳費", f"{s['name']} 繳 {n} 期，共 {n * 4} 堂",
                                    f"金額 NT$ {amount.value():,}\n到期日 {until.isoformat()}（今天起 {n * 30} 天）"):
            if alerts.run(self, payments.create_payment, self.conn, self.get_session(), en.currentData(), n,
                          amount.value(), success="已登記繳費")[0]:
                self.refresh()

    def migrate(self):
        """資料移植：手動輸入舊系統的剩餘堂數與到期日（任何帳號；v1.1.5 起一個視窗填完、只要填原因，列入月報）。"""
        from PySide6.QtCore import QDate
        from scs.config import MIGRATION_MAX_LESSONS
        s = self.current()
        ens = people.list_enrollments(self.conn, student_id=s["id"])
        if not ens:
            alerts.error(self, "請先為學生報名課程")
            return
        warn = QLabel("只在「從舊系統搬資料」時使用：會跳過「一期 4 堂、30 天」的規則。平常繳費請用「繳費」。\n"
                      "每一筆移植都會列入月報；輸入錯誤由管理員以上「沖銷」後重新輸入。")
        warn.setWordWrap(True)
        warn.setStyleSheet("color:#b35c00;")
        en = QComboBox()
        for e in ens:
            en.addItem(people.enrollment_label(e), e["id"])
        lessons_n = QSpinBox()
        lessons_n.setRange(1, MIGRATION_MAX_LESSONS)
        lessons_n.setSuffix(" 堂")
        today = clock.now().date()
        until = QDateEdit(calendarPopup=True)
        until.setDisplayFormat("yyyy-MM-dd")
        until.setDate(QDate(today.year, today.month, today.day).addDays(30))
        paid = QDateEdit(calendarPopup=True)
        paid.setDisplayFormat("yyyy-MM-dd")
        paid.setDate(QDate(today.year, today.month, today.day))
        amount = QSpinBox()
        amount.setRange(0, 1_000_000)
        amount.setSingleStep(100)
        amount.setPrefix("NT$ ")
        note = line()
        note.setPlaceholderText("例如：舊系統 2026/12 剩餘堂數，紙本卡號 A-123")
        d = FormDialog(f"資料移植：{s['name']}",
                       [("w", "", warn), ("e", "課程", en), ("n", "剩餘堂數", lessons_n), ("u", "到期日", until),
                        ("p", "原繳費日", paid), ("a", "剩餘堂數對應金額（不算本月收入）", amount),
                        ("note", "移植原因 *", note)], self)
        d.ok_button.setText("移植")
        d.ok_button.setEnabled(False)
        note.textChanged.connect(lambda t: d.ok_button.setEnabled(bool(t.strip())))     # 沒填原因不能按
        if d.exec() != QDialog.Accepted:
            return
        if alerts.run(self, payments.create_migration, self.conn, self.get_session(), en.currentData(),
                      lessons_n.value(), until.date().toPython().isoformat(), d.text("note"), amount.value(),
                      paid.date().toPython().isoformat(), success="已移植（已列入月報）")[0]:
            self.refresh()
            self.changed.emit()

    def archive(self):
        s = self.current()
        reason, ok = QInputDialog.getText(self, "刪除學生", "刪除原因：")
        if not ok:
            return
        pw = alerts.confirm_critical(self, "刪除學生", f"確定刪除學生「{s['name']}」？\n資料會封存保留，並列入月報摘要。",
                                     f"原因：{reason}", type_text=s["name"])
        if pw is None:
            return
        from scs import auth
        if alerts.run(self, auth.reauthenticate, self.conn, self.get_session(), pw)[0] and alerts.run(
                self, people.archive_student, self.conn, self.get_session(), s["id"], reason, success="已刪除學生")[0]:
            self.refresh()
            self.changed.emit()


class TeachersPage(QWidget):
    changed = Signal()

    def __init__(self, conn, get_session):
        super().__init__()
        self.conn, self.get_session = conn, get_session
        lay = QVBoxLayout(self)
        bar = QHBoxLayout()
        h = QLabel("老師")
        h.setObjectName("h1")
        bar.addWidget(h)
        bar.addStretch()
        for text, fn, kind in (("＋ 新增老師", self.add, "primary"), ("編輯資料", self.edit, None),
                               ("設定可教課程", self.courses, None), ("設定顏色", self.set_color, None),
                               ("刪除老師", self.archive, "danger")):
            b = QPushButton(text)
            if kind:
                b.setProperty("kind", kind)
            b.clicked.connect(fn)
            bar.addWidget(b)
        lay.addLayout(bar)
        self.table = table(["顏色", "姓名", "電話", "聯絡方式", "可教課程", "備註"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Fixed)
        self.table.setColumnWidth(0, 50)
        lay.addWidget(self.table)
        self.refresh()

    def refresh(self):
        self.rows = people.list_teachers(self.conn)
        labels = {c["id"]: people.course_code(c['instrument'], c['level']) or people.course_name(c['instrument'], c['level'])
                  for c in people.list_course_types(self.conn)}
        teaches = {}
        for tid, cid in self.conn.execute("SELECT teacher_id, course_type_id FROM teacher_courses"):  # 一次查完
            teaches.setdefault(tid, []).append(cid)
        fill(self.table, [["", t["name"], mask(t["phone"]), t["contact"],
                           "、".join(labels.get(c, "?") for c in teaches.get(t["id"], [])),
                           t["note"]] for t in self.rows])
        for i, t in enumerate(self.rows):    # 日曆課堂方塊的顏色
            self.table.item(i, 0).setBackground(QColor(people.teacher_color(t["id"], t["color"])))

    def current(self):
        r = self.table.currentRow()
        if 0 <= r < len(self.rows):
            return self.rows[r]
        alerts.error(self, "請先選擇一位老師")
        return None

    def pick_courses(self, selected=()):
        dlg = Dialog(self)
        dlg.setWindowTitle("可教課程")
        lay = QVBoxLayout(dlg)
        grid = QGridLayout()
        boxes = []
        for i, c in enumerate(people.list_course_types(self.conn)):
            cb = QCheckBox(people.course_name(c['instrument'], c['level']))
            cb.setChecked(c["id"] in selected)
            boxes.append((cb, c["id"]))
            grid.addWidget(cb, i // 3, i % 3)
        lay.addLayout(grid)
        ok = QPushButton("確定")
        ok.setProperty("kind", "primary")
        ok.clicked.connect(dlg.accept)
        lay.addWidget(ok)
        enter_confirms(ok)
        if dlg.exec() != QDialog.Accepted:
            return None
        return [cid for cb, cid in boxes if cb.isChecked()]

    def add(self):
        d = FormDialog("新增老師", [("name", "姓名 *", line()), ("phone", "電話", line()), ("contact", "聯絡方式", line()),
                                   ("note", "備註", line())], self)
        if d.exec() != QDialog.Accepted:
            return
        cs = self.pick_courses()
        if cs is None:
            return
        if alerts.confirm(self, "新增老師", f"確定新增老師「{d.text('name')}」？"):
            if alerts.run(self, people.create_teacher, self.conn, self.get_session(), d.text("name"), cs,
                          phone=d.text("phone"), contact=d.text("contact"), note=d.text("note"),
                          success="已新增老師")[0]:
                self.refresh()
                self.changed.emit()

    def edit(self):
        t = self.current()
        if not t:
            return
        d = FormDialog("編輯老師", [("name", "姓名 *", line(t["name"])), ("phone", "電話", line(t["phone"])),
                                   ("contact", "聯絡方式", line(t["contact"])), ("note", "備註", line(t["note"]))], self)
        if d.exec() == QDialog.Accepted and alerts.confirm(self, "修改老師資料", f"確定修改「{t['name']}」？"):
            if alerts.run(self, people.update_teacher, self.conn, self.get_session(), t["id"], name=d.text("name"),
                          phone=d.text("phone"), contact=d.text("contact"), note=d.text("note"), success="已更新")[0]:
                self.refresh()
                self.changed.emit()

    def set_color(self):
        t = self.current()
        if not t:
            return
        from PySide6.QtWidgets import QColorDialog
        c = QColorDialog.getColor(QColor(people.teacher_color(t["id"], t["color"])), self,
                                  f"{t['name']} 的顏色（日曆課堂方塊）")
        if c.isValid() and alerts.run(self, people.update_teacher, self.conn, self.get_session(), t["id"],
                                      color=c.name(), success="已更新顏色")[0]:
            self.refresh()
            self.changed.emit()

    def courses(self):
        t = self.current()
        if not t:
            return
        cs = self.pick_courses(people.teacher_course_ids(self.conn, t["id"]))
        if cs is not None and alerts.confirm(self, "設定可教課程", f"更新「{t['name']}」的可教課程？"):
            if alerts.run(self, people.set_teacher_courses, self.conn, self.get_session(), t["id"], cs,
                          success="已更新")[0]:
                self.refresh()

    def archive(self):
        t = self.current()
        if not t:
            return
        reason, ok = QInputDialog.getText(self, "刪除老師", "刪除原因：")
        if not ok:
            return
        pw = alerts.confirm_critical(self, "刪除老師", f"確定刪除老師「{t['name']}」？（僅管理員以上）", f"原因：{reason}",
                                     type_text=t["name"])
        if pw is not None and alerts.run(self, people.archive_teacher, self.conn, self.get_session(), t["id"], reason,
                                         pw, success="已刪除老師")[0]:
            self.refresh()
            self.changed.emit()
