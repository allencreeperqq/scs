"""學生、老師建檔頁（需求 2、6a）。"""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDateEdit, QDialog, QFormLayout, QFrame,
                               QGridLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QPushButton,
                               QSpinBox, QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from scs import clock
from scs.services import payments, people
from ui import alerts
from ui.notify_dialog import mask
from ui.util import clear_layout


def table(headers):
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setSelectionMode(QAbstractItemView.SingleSelection)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
    t.verticalHeader().setVisible(False)
    return t


def fill(t, rows):
    t.setRowCount(len(rows))
    for i, r in enumerate(rows):
        for j, v in enumerate(r):
            t.setItem(i, j, QTableWidgetItem("" if v is None else str(v)))


class FormDialog(QDialog):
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
        self.search.setPlaceholderText("搜尋姓名或電話後四碼")
        self.search.textChanged.connect(self.refresh)
        bar.addWidget(self.search)
        self.count = QLabel()
        bar.addWidget(self.count)
        bar.addStretch()
        add = QPushButton("＋ 新增學生")
        add.setProperty("kind", "primary")
        add.clicked.connect(self.add)
        bar.addWidget(add)
        lay.addLayout(bar)

        split = QSplitter(Qt.Horizontal)
        self.table = table(["姓名", "年齡", "電話", "剩餘堂數", "最近到期日"])
        self.table.itemSelectionChanged.connect(self.show_detail)
        split.addWidget(self.table)
        self.detail = QFrame()
        self.detail.setObjectName("card")
        self.dl = QVBoxLayout(self.detail)
        split.addWidget(self.detail)
        split.setSizes([500, 600])
        lay.addWidget(split)
        self.refresh()

    def refresh(self):
        today = clock.now().date()
        self.rows = people.search_students(self.conn, self.search.text().strip(), limit=2000)
        data = []
        for s in self.rows:
            sm = payments.student_summary(self.conn, s["id"], today)
            data.append([s["name"], people.age(s["birthday"], today) or "", mask(s["phone"]), sm["remaining"],
                         sm["next_expiry"] or ""])
        fill(self.table, data)
        self.count.setText(f"共 {len(self.rows)} 人")
        self.show_detail()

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
        h = QLabel(s["name"])
        h.setObjectName("h1")
        self.dl.addWidget(h)
        info = QLabel(f"生日：{s['birthday'] or '—'}（{people.age(s['birthday'], today) or '—'} 歲）　"
                      f"電話：{s['phone'] or '—'}\n聯絡方式：{s['contact'] or '—'}　監護人：{s['guardian'] or '—'}\n"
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

        self.dl.addWidget(QLabel("<b>報名課程與繳費</b>"))
        ens = people.list_enrollments(self.conn, student_id=s["id"])
        et = table(["課程", "老師", "繳費日", "期數", "剩餘", "到期日"])
        rows = []
        for e in ens:
            for pid in payments.enrollment_payments(self.conn, e["id"]):
                p = self.conn.execute("SELECT * FROM payments WHERE id = ?", (pid,)).fetchone()
                b = payments.balance(self.conn, pid, today)
                rows.append([f"{e['instrument']}{'一二三'[e['level'] - 1]}級", e["teacher"], p["paid_on"],
                             p["periods"], "已到期" if b.expired else b.remaining, b.valid_until.isoformat()])
            if not payments.enrollment_payments(self.conn, e["id"]):
                rows.append([f"{e['instrument']}{'一二三'[e['level'] - 1]}級", e["teacher"], "尚未繳費", "", "", ""])
        fill(et, rows)
        self.dl.addWidget(et)

        btns = QHBoxLayout()
        for text, fn, kind in (("編輯資料", self.edit, None), ("報名課程", self.enroll, None),
                               ("繳費", self.pay, "primary"), ("刪除學生", self.archive, "danger")):
            b = QPushButton(text)
            if kind:
                b.setProperty("kind", kind)
            b.clicked.connect(fn)
            btns.addWidget(b)
        self.dl.addLayout(btns)

    def _student_form(self, title, s=None):
        bd = QDateEdit(calendarPopup=True)
        bd.setDisplayFormat("yyyy-MM-dd")
        has_bd = QCheckBox("填寫生日")
        if s and s["birthday"]:
            from datetime import date
            d = date.fromisoformat(s["birthday"])
            from PySide6.QtCore import QDate
            bd.setDate(QDate(d.year, d.month, d.day))
            has_bd.setChecked(True)
        box = QWidget()
        hl = QHBoxLayout(box)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.addWidget(has_bd)
        hl.addWidget(bd)
        g = lambda k: s[k] if s else ""
        d = FormDialog(title, [("name", "姓名 *", line(g("name"))), ("birthday", "生日", box),
                               ("phone", "電話", line(g("phone"))), ("contact", "LINE／其他聯絡", line(g("contact"))),
                               ("guardian", "監護人／緊急聯絡", line(g("guardian"))), ("note", "備註", line(g("note")))],
                       self)
        if d.exec() != QDialog.Accepted:
            return None
        return {"name": d.text("name"), "phone": d.text("phone"), "contact": d.text("contact"),
                "guardian": d.text("guardian"), "note": d.text("note"),
                "birthday": bd.date().toPython().isoformat() if has_bd.isChecked() else None}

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

    def enroll(self):
        s = self.current()
        course, teacher = QComboBox(), QComboBox()
        for c in people.list_course_types(self.conn):
            course.addItem(f"{c['instrument']}{'一二三'[c['level'] - 1]}級", c["id"])

        def load_teachers():
            teacher.clear()
            for t in people.teachers_for_course(self.conn, course.currentData()):
                teacher.addItem(t["name"], t["id"])
        course.currentIndexChanged.connect(load_teachers)
        load_teachers()
        d = FormDialog(f"{s['name']} 報名課程", [("c", "課程", course), ("t", "老師", teacher)], self)
        if d.exec() == QDialog.Accepted:
            if teacher.currentData() is None:
                alerts.error(self, "這個課程目前沒有老師可以教，請先到「老師」頁設定")
                return
            if alerts.confirm(self, "報名課程", f"{s['name']} 報名 {course.currentText()}，老師 {teacher.currentText()}？"):
                if alerts.run(self, people.create_enrollment, self.conn, self.get_session(), s["id"],
                              course.currentData(), teacher.currentData(), success="已報名")[0]:
                    self.refresh()

    def pay(self):
        s = self.current()
        ens = people.list_enrollments(self.conn, student_id=s["id"])
        if not ens:
            alerts.error(self, "請先為學生報名課程")
            return
        en = QComboBox()
        for e in ens:
            en.addItem(people.enrollment_label(e), e["id"])
        periods = QSpinBox()
        periods.setRange(1, 6)
        periods.setSuffix(" 期")
        amount = QSpinBox()
        amount.setRange(0, 1_000_000)
        amount.setSingleStep(100)
        amount.setPrefix("NT$ ")
        d = FormDialog("繳費", [("e", "課程", en), ("p", "期數（1 期 4 堂，最多 6 期）", periods), ("a", "金額", amount)], self)
        if d.exec() != QDialog.Accepted:
            return
        n = periods.value()
        until = payments.base_valid_until(clock.now().date(), n)
        if alerts.confirm_important(self, "確認繳費", f"{s['name']} 繳 {n} 期，共 {n * 4} 堂",
                                    f"金額 NT$ {amount.value():,}\n到期日 {until.isoformat()}（今天起 {n * 30} 天）"):
            if alerts.run(self, payments.create_payment, self.conn, self.get_session(), en.currentData(), n,
                          amount.value(), success="已登記繳費")[0]:
                self.refresh()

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
                               ("設定可教課程", self.courses, None), ("刪除老師", self.archive, "danger")):
            b = QPushButton(text)
            if kind:
                b.setProperty("kind", kind)
            b.clicked.connect(fn)
            bar.addWidget(b)
        lay.addLayout(bar)
        self.table = table(["姓名", "電話", "聯絡方式", "可教課程", "備註"])
        lay.addWidget(self.table)
        self.refresh()

    def refresh(self):
        self.rows = people.list_teachers(self.conn)
        labels = {c["id"]: f"{c['instrument']}{'一二三'[c['level'] - 1]}" for c in people.list_course_types(self.conn)}
        fill(self.table, [[t["name"], mask(t["phone"]), t["contact"],
                           "、".join(labels.get(c, "?") for c in people.teacher_course_ids(self.conn, t["id"])),
                           t["note"]] for t in self.rows])

    def current(self):
        r = self.table.currentRow()
        if 0 <= r < len(self.rows):
            return self.rows[r]
        alerts.error(self, "請先選擇一位老師")
        return None

    def pick_courses(self, selected=()):
        dlg = QDialog(self)
        dlg.setWindowTitle("可教課程")
        lay = QVBoxLayout(dlg)
        grid = QGridLayout()
        boxes = []
        for i, c in enumerate(people.list_course_types(self.conn)):
            cb = QCheckBox(f"{c['instrument']}{'一二三'[c['level'] - 1]}級")
            cb.setChecked(c["id"] in selected)
            boxes.append((cb, c["id"]))
            grid.addWidget(cb, i // 3, i % 3)
        lay.addLayout(grid)
        ok = QPushButton("確定")
        ok.setProperty("kind", "primary")
        ok.clicked.connect(dlg.accept)
        lay.addWidget(ok)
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
        pw = alerts.confirm_critical(self, "刪除老師", f"確定刪除老師「{t['name']}」？（僅最高管理員）", f"原因：{reason}",
                                     type_text=t["name"])
        if pw is not None and alerts.run(self, people.archive_teacher, self.conn, self.get_session(), t["id"], reason,
                                         pw, success="已刪除老師")[0]:
            self.refresh()
            self.changed.emit()
