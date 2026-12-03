"""報表中心：月報 PDF（含月度摘要）、老師週行程 PDF（需求 4、10、11）。"""
from pathlib import Path

from PySide6.QtCore import QDate, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDateEdit, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QRadioButton,
                               QSpinBox, QVBoxLayout, QWidget)

from scs import audit, clock
from scs.db import transaction
from scs.reports import data, render
from scs.services import people, report_lock
from ui import alerts
from ui.pdf import html_to_pdf


class ReportsPage(QWidget):
    def __init__(self, conn, get_session):
        super().__init__()
        self.conn, self.get_session = conn, get_session
        lay = QVBoxLayout(self)
        h = QLabel("報表")
        h.setObjectName("h1")
        lay.addWidget(h)

        today = clock.now().date()
        box = QFrame()
        box.setObjectName("card")
        f = QFormLayout(box)
        f.addRow(QLabel("<b>月報表</b>（第一頁為本月摘要，含簽到登記人、請假調課、延長紀錄）"))
        ym = QHBoxLayout()
        self.year, self.month = QSpinBox(), QSpinBox()
        self.year.setRange(2024, 2100)
        self.year.setValue(today.year)
        self.month.setRange(1, 12)
        self.month.setValue(today.month)
        ym.addWidget(self.year)
        ym.addWidget(QLabel("年"))
        ym.addWidget(self.month)
        ym.addWidget(QLabel("月"))
        ym.addStretch()
        f.addRow("月份", ym)
        self.m_teacher, self.m_student = QComboBox(), QComboBox()
        f.addRow("老師", self.m_teacher)
        f.addRow("學生", self.m_student)
        # 要印哪些區塊
        grid = QGridLayout()
        self.sec_boxes = {}
        for i, (key, title) in enumerate(render.SECTIONS):
            cb = QCheckBox(title)
            cb.setChecked(True)
            self.sec_boxes[key] = cb
            grid.addWidget(cb, i // 4, i % 4)
        quick = QHBoxLayout()
        for text, keys in (("全選", None), ("只印全店總覽與查帳", {"overview"}), ("只印學生堂數", {"students"}),
                           ("只印老師堂數", {"teachers"})):
            qb = QPushButton(text)
            qb.clicked.connect(lambda _=False, keys=keys: self.pick_sections(keys))
            quick.addWidget(qb)
        quick.addStretch()
        secw = QWidget()
        sv = QVBoxLayout(secw)
        sv.setContentsMargins(0, 0, 0, 0)
        sv.addLayout(grid)
        sv.addLayout(quick)
        f.addRow("列印項目", secw)
        # 學生堂數要列哪些學生
        self.scope_lessons = QRadioButton("只列本月有排課的學生（較省紙）")
        self.scope_all = QRadioButton("列出全部在學學生（含本月沒排課的）")
        self.scope_lessons.setChecked(True)
        scw = QWidget()
        scl = QVBoxLayout(scw)
        scl.setContentsMargins(0, 0, 0, 0)
        scl.addWidget(self.scope_lessons)
        scl.addWidget(self.scope_all)
        note = QLabel("標記「休」的學生一律不列入學生堂數。")
        note.setObjectName("muted")
        scl.addWidget(note)
        f.addRow("學生堂數", scw)
        b = QPushButton("匯出月報 PDF")
        b.setProperty("kind", "primary")
        b.clicked.connect(self.export_month)
        f.addRow("", b)
        lay.addWidget(box)

        box2 = QFrame()
        box2.setObjectName("card")
        f2 = QFormLayout(box2)
        f2.addRow(QLabel("<b>老師週行程表</b>（日曆格式）"))
        self.w_teacher = QComboBox()
        self.w_date = QDateEdit(calendarPopup=True)
        self.w_date.setDisplayFormat("yyyy-MM-dd")
        self.w_date.setDate(QDate(today.year, today.month, today.day))
        f2.addRow("老師", self.w_teacher)
        f2.addRow("該週任一天", self.w_date)
        wn = QLabel("週行程表是給老師看的，不加密（不含金額）。")
        wn.setObjectName("muted")
        f2.addRow("", wn)
        b2 = QPushButton("匯出週行程 PDF")
        b2.setProperty("kind", "primary")
        b2.clicked.connect(self.export_week)
        f2.addRow("", b2)
        lay.addWidget(box2)

        boxp = QFrame()
        boxp.setObjectName("card")
        vp = QVBoxLayout(boxp)
        vp.addWidget(QLabel("<b>🔒 報表 PDF 密碼（管理員層級）</b>"))
        self.pw_label = QLabel()
        self.pw_label.setWordWrap(True)
        vp.addWidget(self.pw_label)
        rowp = QHBoxLayout()
        self.pw_set = QPushButton("設定／變更報表密碼")
        self.pw_set.clicked.connect(self.set_report_password)
        self.pw_show = QPushButton("查看報表密碼")
        self.pw_show.setToolTip("忘記密碼、或要打開以前的舊報表時使用（會留下紀錄）")
        self.pw_show.clicked.connect(self.show_report_password)
        rowp.addWidget(self.pw_set)
        rowp.addWidget(self.pw_show)
        rowp.addStretch()
        vp.addLayout(rowp)
        lay.addWidget(boxp)

        box3 = QFrame()
        box3.setObjectName("card")
        v3 = QVBoxLayout(box3)
        v3.addWidget(QLabel("<b>每月自動總表</b>"))
        self.hist_label = QLabel()
        self.hist_label.setWordWrap(True)
        v3.addWidget(self.hist_label)
        b3 = QPushButton("開啟 history 資料夾")
        b3.clicked.connect(self.open_history)
        row3 = QHBoxLayout()
        row3.addWidget(b3)
        row3.addStretch()
        v3.addLayout(row3)
        lay.addWidget(box3)
        lay.addStretch()
        self.reload()

    def open_history(self):
        from ui.history import history_dir
        folder = history_dir(self.conn)
        if folder is None:
            alerts.error(self, "目前使用的是暫存資料庫，沒有 history 資料夾")
            return
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def reload(self):
        from ui.history import history_dir
        from scs.db import get_setting
        inf = report_lock.info(self.conn)
        s = self.get_session()
        can = s is not None and s.can(report_lock.PERM)
        if inf:
            self.pw_label.setText(
                f"月報 PDF（含 history 每月自動總表）都會加密，開啟時要輸入報表密碼。"
                f"<br/>目前密碼由 {inf['set_by']} 於 {inf['set_at'][:16]} 設定"
                + ("" if can else "；只有管理員以上可以變更或查看。"))
        else:
            self.pw_label.setText(
                "<span style='color:#c0392b'><b>尚未設定報表密碼</b>：設定之前不能匯出月報，"
                "history 每月自動總表也會等設定好才補做。</span>"
                + ("" if can else "<br/>請管理員以上登入後設定。"))
        self.pw_set.setEnabled(can)
        self.pw_show.setEnabled(can and inf is not None)
        folder = history_dir(self.conn)
        last = get_setting(self.conn, "history_last_month")
        self.hist_label.setText(
            "每過完一個月，系統會自動把上個月的總表（月報 PDF）存到："
            f"<br/><code>{folder}</code><br/>檔名例如「2026年11月_總表.pdf」。"
            f"最近一次自動匯出：{last or '尚未匯出'}")
        for combo, allow_all in ((self.m_teacher, True), (self.w_teacher, False)):
            combo.clear()
            if allow_all:
                combo.addItem("全部老師", None)
            for t in people.list_teachers(self.conn):
                combo.addItem(t["name"], t["id"])
        self.m_student.clear()
        self.m_student.addItem("全部學生", None)
        for s in people.search_students(self.conn, limit=5000):
            self.m_student.addItem(s["name"], s["id"])

    def _save(self, default_name, html, landscape, what, password=None):
        path, _ = QFileDialog.getSaveFileName(self, "儲存 PDF", str(Path.home() / default_name), "PDF (*.pdf)")
        if not path:
            return
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        try:
            html_to_pdf(html, path, landscape=landscape, password=password)
        except (OSError, ValueError) as e:
            alerts.error(self, f"PDF 匯出失敗：{e}")
            return
        s = self.get_session()
        with transaction(self.conn):
            audit.log(self.conn, s.user_id, "report.export",
                      after={"what": what, "path": path, "encrypted": bool(password)})
        alerts.info(self, "已匯出 PDF（已加密，開啟時要輸入報表密碼）" if password else "已匯出 PDF")
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def set_report_password(self):
        d = ReportPasswordDialog(self, first=not report_lock.is_set(self.conn))
        if d.exec() != QDialog.Accepted:
            return
        if alerts.run(self, report_lock.set_password, self.conn, self.get_session(), d.new.text(), d.login.text(),
                      success="已設定報表密碼")[0]:
            self.reload()
            from ui.history import export_due
            try:
                export_due(self.conn)          # 之前因為沒有密碼而延後的每月總表，現在補做
            except Exception:                  # noqa: BLE001 —— 補做失敗不影響設定
                pass
            self.reload()

    def show_report_password(self):
        pw = alerts.confirm_critical(self, "查看報表密碼", "請輸入您的登入密碼。",
                                     "會顯示目前與以前用過的報表密碼（舊報表用當時的密碼開啟），並留下紀錄。")
        if pw is None:
            return
        ok, rows = alerts.run(self, report_lock.reveal, self.conn, self.get_session(), pw)
        if not ok:
            return
        lines = [f"{'目前' if i == 0 else '以前'}：{p}　（{by} 於 {at[:16]} 設定"
                 + ("，之後匯出的報表都用這組）" if i == 0 else f"，用於 {at[:10]} ～ {rows[i - 1][0][:10]} 匯出的報表）")
                 for i, (at, by, p) in enumerate(rows)]
        d = QDialog(self)
        d.setWindowTitle("報表密碼")
        v = QVBoxLayout(d)
        lab = QLabel("\n".join(lines))
        from PySide6.QtCore import Qt
        lab.setTextInteractionFlags(Qt.TextSelectableByMouse)
        v.addWidget(lab)
        bb = QDialogButtonBox(QDialogButtonBox.Ok)
        bb.accepted.connect(d.accept)
        v.addWidget(bb)
        d.exec()

    def export_month(self):
        from scs.auth import require
        s = self.get_session()
        if not alerts.run(self, require, s, "report_export")[0]:
            return
        password = report_lock.current(self.conn)
        if not password:
            alerts.error(self, "尚未設定報表密碼，不能匯出月報。\n請管理員以上在本頁「報表 PDF 密碼」設定後再匯出。")
            return
        y, m = self.year.value(), self.month.value()
        sections = {k for k, cb in self.sec_boxes.items() if cb.isChecked()}
        if not sections:
            alerts.error(self, "請至少勾選一個要列印的項目")
            return
        rep = data.monthly_report(self.conn, y, m, teacher_id=self.m_teacher.currentData(),
                                  student_id=self.m_student.currentData(), generated_by=s.display_name,
                                  student_scope="all" if self.scope_all.isChecked() else "lessons")
        filt = "".join(f"（{c.currentText()}）" for c in (self.m_teacher, self.m_student) if c.currentData())
        self._save(f"月報_{y}-{m:02d}{filt}.pdf", render.monthly_html(rep, filt, sections), True,
                   f"月報 {y}-{m:02d}{filt}（{'、'.join(t for k, t in render.SECTIONS if k in sections)}）",
                   password=password)

    def pick_sections(self, keys):
        for k, cb in self.sec_boxes.items():
            cb.setChecked(keys is None or k in keys)

    def export_week(self):
        if self.w_teacher.currentData() is None:
            alerts.error(self, "請先建立老師")
            return
        w = data.teacher_week(self.conn, self.w_teacher.currentData(), self.w_date.date().toPython())
        self._save(f"週行程_{w['teacher']}_{w['days'][0]}.pdf", render.week_html(w), True,
                   f"週行程 {w['teacher']} {w['days'][0]}")


class ReportPasswordDialog(QDialog):
    def __init__(self, parent, first=True):
        super().__init__(parent)
        self.setWindowTitle("設定報表密碼" if first else "變更報表密碼")
        self.setMinimumWidth(440)
        v = QVBoxLayout(self)
        msg = QLabel("月報 PDF 會用這組密碼加密，開啟 PDF 時要輸入。請交給需要看報表的管理員保管。"
                     + ("" if first else "<br/><b>注意：以前匯出的 PDF 仍是舊密碼</b>（可用「查看報表密碼」找到）。"))
        msg.setWordWrap(True)
        v.addWidget(msg)
        f = QFormLayout()
        self.new, self.again, self.login = QLineEdit(), QLineEdit(), QLineEdit()
        for w in (self.new, self.again, self.login):
            w.setEchoMode(QLineEdit.Password)
        self.new.setPlaceholderText(f"至少 {report_lock.MIN_LEN} 個字")
        f.addRow("新的報表密碼", self.new)
        f.addRow("再輸入一次", self.again)
        f.addRow("您的登入密碼", self.login)
        v.addLayout(f)
        self.err = QLabel()
        self.err.setStyleSheet("color:#c0392b;")
        v.addWidget(self.err)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("儲存")
        bb.button(QDialogButtonBox.Cancel).setText("取消")
        bb.accepted.connect(self.check)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)

    def check(self):
        if len(self.new.text()) < report_lock.MIN_LEN:
            self.err.setText(f"報表密碼至少 {report_lock.MIN_LEN} 個字")
        elif self.new.text() != self.again.text():
            self.err.setText("兩次輸入的報表密碼不一樣")
        elif not self.login.text():
            self.err.setText("請輸入您的登入密碼")
        else:
            self.accept()
