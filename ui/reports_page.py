"""報表中心：月報 PDF（含月度摘要）、老師週行程 PDF（需求 4、10、11）。"""
from pathlib import Path

from PySide6.QtCore import QDate, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDateEdit, QDialogButtonBox, QFileDialog, QFormLayout,
                               QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QRadioButton,
                               QSpinBox, QVBoxLayout, QWidget)

from shiboken6 import isValid

from scs import audit, clock
from scs.db import transaction
from scs.reports import data, render
from scs.services import people, report_lock
from ui import alerts
from ui.pdf import html_to_pdf
from ui.report_job import MonthJob
from ui.util import Dialog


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
        self.month_button = b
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
        vp.addWidget(QLabel("<b>🔒 報表 PDF 密碼＝最高管理員的登入密碼</b>"))
        self.pw_label = QLabel()
        self.pw_label.setWordWrap(True)
        vp.addWidget(self.pw_label)
        rowp = QHBoxLayout()
        self.pw_show = QPushButton("查看 v0.7 舊報表密碼")
        self.pw_show.setToolTip("v0.7 版匯出的 PDF 用的是當時另外設定的報表密碼；要打開那些舊檔案時使用（會留下紀錄）")
        self.pw_show.clicked.connect(self.show_report_password)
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
        s = self.get_session()
        if report_lock.is_set(self.conn):
            self.pw_label.setText(
                "月報 PDF（含 history 每月自動總表）都會加密，開啟時要輸入<b>最高管理員的登入密碼</b>。"
                "<br/>最高管理員改密碼後，之後匯出的報表用新密碼；以前匯出的 PDF 仍要用當時的密碼打開。")
        else:
            self.pw_label.setText(
                "<span style='color:#c0392b'><b>最高管理員還沒有登入過</b>：最高管理員登入一次之後才能匯出月報，"
                "history 每月自動總表也會等到那時候才補做。</span>")
        legacy = report_lock.has_legacy(self.conn)
        self.pw_show.setVisible(legacy)
        self.pw_show.setEnabled(legacy and s is not None and s.can(report_lock.PERM))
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

    def _ask_path(self, default_name):
        path, _ = QFileDialog.getSaveFileName(self, "儲存 PDF", str(Path.home() / default_name), "PDF (*.pdf)")
        return path + ".pdf" if path and not path.lower().endswith(".pdf") else path

    def _log_export(self, session, what, path, encrypted):
        with transaction(self.conn):
            audit.log(self.conn, session.user_id, "report.export",
                      after={"what": what, "path": path, "encrypted": encrypted})

    def show_report_password(self):
        pw = alerts.confirm_critical(self, "查看 v0.7 舊報表密碼", "請輸入您的登入密碼。",
                                     "會顯示 v0.7 版用過的報表密碼（打開當時匯出的 PDF 用），並留下紀錄。")
        if pw is None:
            return
        ok, rows = alerts.run(self, report_lock.reveal_legacy, self.conn, self.get_session(), pw)
        if not ok:
            return
        lines = [f"{p}　（{by} 於 {at[:16]} 設定"
                 + ("，用於這之後到改用最高管理員密碼前匯出的報表）" if i == 0
                    else f"，用於 {at[:10]} ～ {rows[i - 1][0][:10]} 匯出的報表）")
                 for i, (at, by, p) in enumerate(rows)]
        lines.append("\n升級到 v0.8 之後匯出的報表，請用最高管理員的登入密碼打開。")
        d = Dialog(self)
        d.setWindowTitle("v0.7 舊報表密碼")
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
        keys = report_lock.keys(self.conn)
        if not keys:
            alerts.error(self, "最高管理員還沒有登入過，還不能匯出月報。\n"
                               "月報會用最高管理員的登入密碼加密：請最高管理員登入一次後再匯出。")
            return
        y, m = self.year.value(), self.month.value()
        sections = {k for k, cb in self.sec_boxes.items() if cb.isChecked()}
        if not sections:
            alerts.error(self, "請至少勾選一個要列印的項目")
            return
        filt = "".join(f"（{c.currentText()}）" for c in (self.m_teacher, self.m_student) if c.currentData())
        path = self._ask_path(f"月報_{y}-{m:02d}{filt}.pdf")
        if not path:
            return
        what = f"月報 {y}-{m:02d}{filt}（{'、'.join(t for k, t in render.SECTIONS if k in sections)}）"
        # 在另一個程序產生，這段時間可以照常使用（v1.1.9）
        job = MonthJob(self.conn, {
            "year": y, "month": m, "path": path, "generated_by": s.display_name, "now": clock.ts(clock.now()),
            "teacher_id": self.m_teacher.currentData(), "student_id": self.m_student.currentData(),
            "student_scope": "all" if self.scope_all.isChecked() else "lessons",
            "title_filter": filt, "sections": sorted(sections)}, keys)
        self.month_button.setEnabled(False)
        self.month_button.setText("正在產生月報…")

        def done(error):
            if not error:
                self._log_export(s, what, path, True)       # 中途換頁或交班也照樣留下紀錄
            if not isValid(self):
                return
            self.month_button.setEnabled(True)
            self.month_button.setText("匯出月報 PDF")
            if error:
                alerts.error(self, f"PDF 匯出失敗：{error}")
                return
            alerts.info(self, "已匯出 PDF（已加密，開啟時要輸入最高管理員的登入密碼）")
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))
        job.done.connect(done)
        job.start()

    def pick_sections(self, keys):
        for k, cb in self.sec_boxes.items():
            cb.setChecked(keys is None or k in keys)

    def export_week(self):
        if self.w_teacher.currentData() is None:
            alerts.error(self, "請先建立老師")
            return
        w = data.teacher_week(self.conn, self.w_teacher.currentData(), self.w_date.date().toPython())
        path = self._ask_path(f"週行程_{w['teacher']}_{w['days'][0]}.pdf")
        if not path:
            return
        try:
            html_to_pdf(render.week_html(w), path, landscape=True)
        except (OSError, ValueError) as e:
            alerts.error(self, f"PDF 匯出失敗：{e}")
            return
        self._log_export(self.get_session(), f"週行程 {w['teacher']} {w['days'][0]}", path, False)
        alerts.info(self, "已匯出 PDF")
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))
