"""點擊課堂方塊後的簽到面板（需求 5）與請假／調課／取消。"""
from PySide6.QtWidgets import (QComboBox, QDialog, QFormLayout, QGridLayout, QHBoxLayout, QInputDialog, QLabel,
                               QLineEdit, QPushButton, QSpinBox, QVBoxLayout)

from scs import clock
from scs.config import DEFAULT_EXTENSION_DAYS
from scs.errors import SCSError
from scs.services import attendance, leave, lessons, payments, review
from ui import alerts
from ui.notify_dialog import NotifyDialog
from ui.util import clear_layout
from ui.schedule_dialog import ScheduleDialog


def load_lesson(conn, lesson_id):
    row = conn.execute("SELECT lesson_date FROM lessons WHERE id = ?", (lesson_id,)).fetchone()
    for r in lessons.lessons_between(conn, row[0], row[0], include_cancelled=True):
        if r["id"] == lesson_id:
            return r


class LeaveDialog(QDialog):
    def __init__(self, lesson, parent=None):
        super().__init__(parent)
        self.setWindowTitle("請假登記")
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.party = QComboBox()
        self.party.addItem(f"學生（{lesson['student']}）", "student")
        self.party.addItem(f"老師（{lesson['teacher']}）", "teacher")
        self.ltype = QComboBox()
        self.ltype.addItems(leave.LEAVE_TYPES)
        self.method = QComboBox()
        self.method.addItems(leave.NOTIFY_METHODS)
        self.reason = QLineEdit()
        form.addRow("請假方", self.party)
        form.addRow("假別", self.ltype)
        form.addRow("得知方式", self.method)
        form.addRow("原因", self.reason)
        lay.addLayout(form)
        note = QLabel("學生請假不延長到期日，須在期限內調課；老師請假可申請延長（需管理員以上核准）。\n"
                      "課堂開始後才登記的請假，需重新輸入密碼。")
        note.setObjectName("muted")
        note.setWordWrap(True)
        lay.addWidget(note)
        row = QHBoxLayout()
        row.addStretch()
        c, ok = QPushButton("取消"), QPushButton("送出")
        ok.setProperty("kind", "primary")
        c.clicked.connect(self.reject)
        ok.clicked.connect(self.accept)
        row.addWidget(c)
        row.addWidget(ok)
        lay.addLayout(row)
        from ui.util import enter_confirms
        enter_confirms(ok, c)


class LessonDialog(QDialog):
    def __init__(self, conn, session, lesson_id, parent=None):
        super().__init__(parent)
        self.conn, self.session, self.lesson_id = conn, session, lesson_id
        self.changed = False
        self.setWindowTitle("課堂")
        self.setMinimumWidth(640)
        self.lay = QVBoxLayout(self)
        self.build()

    def clear(self):
        clear_layout(self.lay)

    def build(self):
        self.clear()
        L = self.L = load_lesson(self.conn, self.lesson_id)
        h = QLabel(f"{L['student']}　{L['instrument']}{'一二三'[L['level'] - 1]}級")
        h.setObjectName("h1")
        self.lay.addWidget(h)
        self.lay.addWidget(QLabel(f"{L['lesson_date']}　{L['start_time']}–{lessons.slot_end(L['start_time'])}　"
                                  f"{L['room']}　老師：{L['teacher']}"))
        st = QLabel(f"狀態：{lessons.STATUS_LABELS[L['status']]}"
                    + (f"（{L['status_note']}）" if L["status_note"] else ""))
        st.setStyleSheet("font-weight:bold;")
        self.lay.addWidget(st)
        b = payments.balance(self.conn, L["payment_id"], clock.now().date())
        self.lay.addWidget(QLabel(f"此筆繳費剩餘 {b.remaining} 堂，到期日 {b.valid_until.isoformat()}"))

        checks = attendance.active_checks(self.conn, self.lesson_id)
        grid = QGridLayout()
        for col, party in enumerate(("student", "teacher")):
            label = attendance.PARTY_LABELS[party]
            c = checks.get(party)
            btn = QPushButton(f"✅ {label}已到課\n{c['checked_at'][11:16]}　登記：{c['by_name']}" if c
                              else f"☐ {label}已到課")
            btn.setMinimumHeight(70)
            btn.setStyleSheet("font-size:16px;" + ("background:#d6f2de;" if c else ""))
            btn.setEnabled(L["status"] in ("scheduled", "completed"))
            btn.clicked.connect(lambda _=False, p=party, done=bool(c): self.toggle(p, done))
            grid.addWidget(btn, 0, col)
        self.lay.addLayout(grid)
        hint = QLabel("學生與老師兩者都勾選後，這堂課才算完成。")
        hint.setObjectName("muted")
        self.lay.addWidget(hint)

        row = QHBoxLayout()
        if L["status"] == "scheduled" and not checks:
            for text, fn in (("請假", self.do_leave), ("調整時間／教室", self.do_edit), ("取消課堂", self.do_cancel)):
                bt = QPushButton(text)
                bt.clicked.connect(fn)
                row.addWidget(bt)
        if L["status"] == "scheduled" and "student" not in checks and clock.now() >= lessons.lesson_start(L):
            bt = QPushButton("標記缺席（扣堂）")
            bt.setProperty("kind", "danger")
            bt.clicked.connect(self.do_absent)
            row.addWidget(bt)
        if L["status"] == "leave":
            has_makeup = self.conn.execute("SELECT 1 FROM lessons WHERE makeup_of = ? AND status != 'cancelled'",
                                           (self.lesson_id,)).fetchone()
            if not has_makeup:
                bt = QPushButton("安排調課")
                bt.setProperty("kind", "primary")
                bt.clicked.connect(self.do_makeup)
                row.addWidget(bt)
            lr = self.conn.execute("SELECT * FROM leave_requests WHERE lesson_id = ? ORDER BY id DESC LIMIT 1",
                                   (self.lesson_id,)).fetchone()
            if lr and lr["party"] == "teacher" and not self.conn.execute(
                    "SELECT 1 FROM payment_extensions WHERE leave_request_id = ? AND status != 'rejected'",
                    (lr["id"],)).fetchone():
                bt = QPushButton("申請延長到期日")
                bt.clicked.connect(lambda: self.do_extension(lr["id"]))
                row.addWidget(bt)
        row.addStretch()
        close = QPushButton("關閉")
        close.clicked.connect(self.accept)
        row.addWidget(close)
        self.lay.addLayout(row)
        # Enter 只會「關閉」，不會誤按到簽到、缺席等按鈕
        for b in self.findChildren(QPushButton):
            b.setAutoDefault(False)
        close.setDefault(True)

    # ----- 動作 -----
    def after(self, notify=False):
        self.changed = True
        if notify:
            NotifyDialog(self.conn, self.session, self.lesson_id, self).exec()
        self.build()

    def toggle(self, party, done):
        label = attendance.PARTY_LABELS[party]
        if not done:
            late = None
            if self.L["lesson_date"] < clock.now().date().isoformat():
                late, ok = QInputDialog.getText(self, "補登簽到", "這是過去日期的課，請填寫補登原因：")
                if not ok:
                    return
            ok, completed = alerts.run(self, attendance.check_in, self.conn, self.session, self.lesson_id, party,
                                       late_reason=late)
            if ok:
                alerts.info(self, f"{label}已到課" + ("，本堂完成 ✅" if completed else ""))
                self.after()
            return
        reason = alerts.ask_reason(self, "取消勾選", f"確定取消「{label}已到課」？",
                                   f"{self.L['lesson_date']} {self.L['start_time']}　{self.L['student']}")
        if reason is None:
            return
        if self.L["status"] == "completed":
            pw = alerts.confirm_critical(self, "撤銷已完成課堂", "這堂課已完成並計入堂數，撤銷會影響薪資與堂數計算。",
                                         f"原因：{reason}")
            if pw is None:
                return
        else:
            pw = None
        if alerts.run(self, attendance.revoke_check, self.conn, self.session, self.lesson_id, party, reason,
                      password=pw, success="已取消勾選")[0]:
            self.after()

    def do_leave(self):
        d = LeaveDialog(self.L, self)
        if d.exec() != QDialog.Accepted:
            return
        pw = None
        late = clock.now() >= lessons.lesson_start(self.L)
        detail = f"{d.party.currentText()}　{d.ltype.currentText()}　{d.reason.text()}"
        if late:
            pw = alerts.confirm_critical(self, "課堂開始後才請假", "這堂課已經開始，事後登記請假需重新輸入密碼，"
                                         "並會列入月報摘要。", detail)
            if pw is None:
                return
        elif not alerts.confirm_important(self, "請假登記", "確定登記請假？", detail):
            return
        if alerts.run(self, leave.request_leave, self.conn, self.session, self.lesson_id, d.party.currentData(),
                      d.ltype.currentText(), d.method.currentText(), d.reason.text(), password=pw,
                      success="已登記請假")[0]:
            self.after(notify=True)

    def do_edit(self):
        d = ScheduleDialog(self.conn, self.session, "edit", self.L, parent=self)
        if d.exec() == QDialog.Accepted:
            self.after(notify=True)

    def do_makeup(self):
        d = ScheduleDialog(self.conn, self.session, "makeup", self.L, parent=self)
        if d.exec() == QDialog.Accepted:
            self.changed = True
            NotifyDialog(self.conn, self.session, d.result_lesson_id, self).exec()
            self.build()

    def do_cancel(self):
        reason = alerts.ask_reason(self, "取消課堂", "確定取消這堂課？取消不扣堂。",
                                   f"{self.L['lesson_date']} {self.L['start_time']}　{self.L['student']}／"
                                   f"{self.L['teacher']}／{self.L['room']}")
        if reason is None:
            return
        if alerts.run(self, lessons.cancel_lesson, self.conn, self.session, self.lesson_id, reason,
                      success="已取消課堂")[0]:
            self.after(notify=True)

    def do_absent(self):
        reason = alerts.ask_reason(self, "標記缺席", f"{self.L['student']} 未到也沒有事先請假？",
                                   "缺席會扣學生 1 堂，且不計入老師堂數。", default="未到也沒有事先請假")
        if reason is None:
            return
        if alerts.run(self, review.mark_absent, self.conn, self.session,
                      self.lesson_id, reason=reason, success="已標記缺席")[0]:
            self.after()

    def do_extension(self, leave_request_id):
        days, ok = QInputDialog.getInt(self, "申請延長到期日", "延長天數：", DEFAULT_EXTENSION_DAYS, 1, 60)
        if not ok:
            return
        reason, ok = QInputDialog.getText(self, "申請延長到期日", "原因（老師因素）：")
        if not ok:
            return
        if alerts.run(self, leave.request_extension, self.conn, self.session, leave_request_id, reason, days=days,
                      success="已送出申請，等待管理員以上核准")[0]:
            self.after()
