"""新增課堂／調課／安排請假後的調課。"""
from datetime import date

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (QComboBox, QDateEdit, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                               QPushButton, QSpinBox, QVBoxLayout)

from scs.errors import SCSError
from scs import clock
from scs.services import leave, lessons, payments, people
from ui import alerts
from ui.util import Dialog


def qdate(d):
    return QDate(d.year, d.month, d.day)


class ScheduleDialog(Dialog):
    """mode: 'new' 新增、'edit' 調整既有課堂、'makeup' 為請假課堂安排調課。"""

    def __init__(self, conn, session, mode="new", lesson=None, day=None, slot=None, parent=None, room_id=None):
        super().__init__(parent)
        self.conn, self.session, self.mode, self.lesson = conn, session, mode, lesson
        # 日檢視雙擊某教室欄時預先選好該教室；調整既有的課時預設留在原本的教室
        self.preferred_room = room_id if room_id is not None else (lesson["room_id"] if lesson is not None else None)
        self.chosen_room = None
        self.extend_payment = None
        self.result_lesson_id = None
        self.setWindowTitle({"new": "新增課堂", "edit": "調整課堂", "makeup": "安排調課"}[mode])
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        form = QFormLayout()

        self.search = QLineEdit()
        self.search.setPlaceholderText("輸入學生姓名或電話後四碼篩選")
        self.enrollment = QComboBox()
        if mode == "new":
            form.addRow("搜尋學生", self.search)
            form.addRow("學生／課程", self.enrollment)
            self.search.textChanged.connect(self.load_enrollments)
        else:
            form.addRow("學生／課程", QLabel(f"{lesson['student']}｜"
                                         f"{people.course_name(lesson['instrument'], lesson['level'])}"))

        self.date = QDateEdit(calendarPopup=True)
        self.date.setDisplayFormat("yyyy-MM-dd")
        d0 = day or (date.fromisoformat(lesson["lesson_date"]) if mode == "edit" else date.today())
        self.date.setDate(qdate(d0))
        form.addRow("日期", self.date)
        self.slot = QComboBox()
        self.slot.addItems([f"{s}–{lessons.slot_end(s)}" for s in lessons.slots(conn)])
        s0 = slot or (lesson["start_time"] if mode == "edit" else None)
        if s0 in lessons.slots(conn):
            self.slot.setCurrentIndex(lessons.slots(conn).index(s0))
        form.addRow("時段", self.slot)
        self.teacher = QComboBox()
        if mode == "edit":
            form.addRow("老師", self.teacher)
        self.room = QComboBox()
        self.room.activated.connect(lambda _i: setattr(self, "chosen_room", self.room.currentData()))
        form.addRow("教室（只列出空的）", self.room)
        self.repeat = QSpinBox()
        self.repeat.setRange(1, 24)
        self.repeat.setSuffix(" 週")
        if mode == "new":
            form.addRow("每週同時段重複", self.repeat)
        lay.addLayout(form)

        self.info = QLabel("")
        self.info.setObjectName("muted")
        self.info.setWordWrap(True)
        lay.addWidget(self.info)
        self.extend_btn = QPushButton("申請延長時間…")
        self.extend_btn.setToolTip("送出後由管理員以上在首頁核准，核准後就能排到新的到期日")
        self.extend_btn.clicked.connect(self.ask_extend)
        self.extend_btn.setVisible(False)
        lay.addWidget(self.extend_btn, 0, Qt.AlignLeft)
        row = QHBoxLayout()
        row.addStretch()
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        ok = QPushButton("儲存")
        ok.setProperty("kind", "primary")
        ok.clicked.connect(self.save)
        row.addWidget(cancel)
        row.addWidget(ok)
        lay.addLayout(row)
        from ui.util import enter_confirms
        enter_confirms(ok, cancel)

        for sig in (self.date.dateChanged, self.slot.currentIndexChanged, self.enrollment.currentIndexChanged,
                    self.teacher.currentIndexChanged):
            sig.connect(self.refresh)
        if mode == "new":
            self.load_enrollments()   # 必須在所有欄位建立後才載入（會呼叫 refresh）
        else:
            self.refresh()

    # ----- 資料 -----
    def load_enrollments(self):
        self.enrollment.blockSignals(True)
        self.enrollment.clear()
        for e in people.list_enrollments(self.conn, keyword=self.search.text().strip(), exclude_on_leave=True):
            self.enrollment.addItem(people.enrollment_label(e), e["id"])
        self.enrollment.blockSignals(False)
        self.refresh()

    def enrollment_id(self):
        return self.enrollment.currentData() if self.mode == "new" else self.lesson["enrollment_id"]

    def day(self):
        return self.date.date().toPython()

    def start_time(self):
        return lessons.slots(self.conn)[self.slot.currentIndex()]

    def refresh(self):
        eid = self.enrollment_id()
        self.extend_btn.setVisible(False)
        self.room.clear()
        if eid is None:
            self.info.setText("找不到符合的學生報名資料（請先到「學生」頁建立報名與繳費）")
            return
        ignore = self.lesson["id"] if self.mode == "edit" else None
        if self.mode == "edit" and self.teacher.count() == 0:
            self.teacher.blockSignals(True)
            for t in people.teachers_for_course(self.conn, self.lesson["course_type_id"]):
                self.teacher.addItem(t["name"], t["id"])
            self.teacher.setCurrentIndex(max(0, self.teacher.findData(self.lesson["teacher_id"])))
            self.teacher.blockSignals(False)
        for r in lessons.available_rooms(self.conn, eid, self.day(), self.start_time(), ignore_lesson_id=ignore):
            self.room.addItem(f"{r['name']}（{people.equipment_text(r['equipment_tags']) or '一般'}）", r["id"])
        for want in (self.chosen_room, self.preferred_room):      # 自己選過的教室還空著就不要跳掉
            if want is not None and self.room.findData(want) >= 0:
                self.room.setCurrentIndex(self.room.findData(want))
                break
        problems = self.problems(eid, ignore)
        if problems:
            self.info.setText("⚠ 現在不能排，原因：\n" + "\n".join("・" + p for p in problems))
            return
        pid = (self.lesson["payment_id"] if self.mode != "new"
               else payments.pick_payment_for(self.conn, eid, self.day()))
        b = payments.balance(self.conn, pid, self.day())
        self.info.setText(f"此筆繳費：剩餘 {b.remaining} 堂，其中尚未排課 {b.unscheduled} 堂，"
                          f"到期日 {b.valid_until.isoformat()}（到期日後不能排課）")

    def problems(self, eid, ignore):
        """這個日期、時段不能排的全部原因（v1.1.10：按儲存之前就先列出來）；超過到期日時顯示申請延長的按鈕。"""
        d, t = self.day(), self.start_time()
        teacher = self.teacher.currentData() if self.mode == "edit" else None
        out = lessons.find_conflicts(self.conn, eid, d, t, None, teacher, ignore_lesson_id=ignore)
        if self.room.count() == 0:
            if lessons.room_count(self.conn) == 0:
                out.append("系統裡還沒有任何教室，請管理員以上到「系統管理 → 教室與時段」新增教室")
            else:
                out.append("這個時段所有教室都被使用了，請換時段")
                out += [x.replace(f" 在 {d.isoformat()} {t}", "")      # 每間一行，日期時段上面已經有了
                        for x in lessons.unavailable_room_reasons(self.conn, d, t, ignore)]
        why, self.extend_payment = self.credit_problems(eid, d)
        out += why
        if self.extend_payment is not None:
            no = leave.why_cannot_extend(self.conn, self.extend_payment, clock.now().date())
            if no is None:
                self.extend_btn.setVisible(True)
            else:
                out.append(no)
        return out

    def credit_problems(self, eid, d):
        if self.mode == "new":
            if payments.pick_payment_for(self.conn, eid, d) is not None:
                return [], None
            return payments.why_no_credit(self.conn, eid, d)
        pid = self.lesson["payment_id"]
        b = payments.balance(self.conn, pid, d)
        if self.mode == "makeup":
            return ([], None) if b.unscheduled > 0 else payments.why_no_credit(self.conn, eid, d, pid)
        if d <= b.valid_until:                     # 調整既有的課：堂數已經算在裡面，只看到期日
            return [], None
        return [lessons.past_expiry(d, b.valid_until)], pid

    def ask_extend(self):
        from ui.extension_dialog import ask_extension
        if ask_extension(self, self.conn, self.session, self.extend_payment):
            self.refresh()

    # ----- 儲存 -----
    def save(self):
        if self.room.count() == 0:
            alerts.error(self, self.info.text().removeprefix("⚠ "))
            return
        d, t, room = self.day(), self.start_time(), self.room.currentData()
        desc = f"{d.isoformat()} {t}–{lessons.slot_end(t)}，{self.room.currentText()}"
        try:
            if self.mode == "new":
                n = self.repeat.value()
                if not alerts.confirm(self, "新增課堂", f"確定新增 {self.enrollment.currentText()}？",
                                      desc + (f"\n每週重複，共 {n} 堂" if n > 1 else "")):
                    return
                if n > 1:
                    ids = lessons.schedule_weekly(self.conn, self.session, self.enrollment_id(), d, t, room, n)
                    self.result_lesson_id = ids[0]
                else:
                    self.result_lesson_id = lessons.schedule_lesson(self.conn, self.session, self.enrollment_id(),
                                                                    d, t, room)
            elif self.mode == "makeup":
                reason = alerts.ask_reason(self, "安排調課", "確定安排調課？",
                                           f"原本：{self.lesson['lesson_date']} {self.lesson['start_time']}（已請假）\n"
                                           f"調到：{desc}", default=self.lesson["status_note"] or "")
                if reason is None:
                    return
                self.result_lesson_id = lessons.schedule_lesson(self.conn, self.session, self.enrollment_id(), d, t,
                                                                room, makeup_of=self.lesson["id"], reason=reason)
            else:
                before = f"{self.lesson['lesson_date']} {self.lesson['start_time']}，{self.lesson['room']}，" \
                         f"{self.lesson['teacher']}"
                reason = alerts.ask_reason(self, "調整課堂", "確定要調整這堂課？",
                                           f"原本：{before}\n改為：{desc}，{self.teacher.currentText()}")
                if reason is None:
                    return
                lessons.reschedule_lesson(self.conn, self.session, self.lesson["id"], d, t, room,
                                          self.teacher.currentData(), reason=reason)
                self.result_lesson_id = self.lesson["id"]
        except SCSError as e:
            alerts.error(self, e)
            return
        self.accept()
