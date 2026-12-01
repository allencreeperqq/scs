"""報表中心：月報 PDF（含月度摘要）、老師週行程 PDF（需求 4、10、11）。"""
from pathlib import Path

from PySide6.QtCore import QDate, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QComboBox, QDateEdit, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QLabel,
                               QPushButton, QSpinBox, QVBoxLayout, QWidget)

from scs import audit, clock
from scs.db import transaction
from scs.reports import data, render
from scs.services import people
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
        b2 = QPushButton("匯出週行程 PDF")
        b2.setProperty("kind", "primary")
        b2.clicked.connect(self.export_week)
        f2.addRow("", b2)
        lay.addWidget(box2)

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

    def _save(self, default_name, html, landscape, what):
        path, _ = QFileDialog.getSaveFileName(self, "儲存 PDF", str(Path.home() / default_name), "PDF (*.pdf)")
        if not path:
            return
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        html_to_pdf(html, path, landscape=landscape)
        s = self.get_session()
        with transaction(self.conn):
            audit.log(self.conn, s.user_id, "report.export", after={"what": what, "path": path})
        alerts.info(self, "已匯出 PDF")
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def export_month(self):
        from scs.auth import require
        s = self.get_session()
        if not alerts.run(self, require, s, "report_export")[0]:
            return
        y, m = self.year.value(), self.month.value()
        rep = data.monthly_report(self.conn, y, m, teacher_id=self.m_teacher.currentData(),
                                  student_id=self.m_student.currentData(), generated_by=s.display_name)
        filt = "".join(f"（{c.currentText()}）" for c in (self.m_teacher, self.m_student) if c.currentData())
        self._save(f"月報_{y}-{m:02d}{filt}.pdf", render.monthly_html(rep, filt), True, f"月報 {y}-{m:02d}{filt}")

    def export_week(self):
        if self.w_teacher.currentData() is None:
            alerts.error(self, "請先建立老師")
            return
        w = data.teacher_week(self.conn, self.w_teacher.currentData(), self.w_date.date().toPython())
        self._save(f"週行程_{w['teacher']}_{w['days'][0]}.pdf", render.week_html(w), True,
                   f"週行程 {w['teacher']} {w['days'][0]}")
