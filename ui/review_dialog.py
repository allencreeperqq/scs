"""每日 21:00 核對視窗（需求 9）。"""
from PySide6.QtWidgets import (QHBoxLayout, QInputDialog, QLabel, QPushButton, QTableWidgetItem,
                               QVBoxLayout)
from PySide6.QtGui import QColor

from scs import clock
from scs.services import review
from ui import alerts
from ui.lesson_dialog import LessonDialog
from ui.people_pages import table
from ui.util import Dialog

CAT_COLORS = {"completed": "#d6f2de", "leave": "#ece6f7", "absent": "#fbdada",
              "only_student": "#fff1c9", "only_teacher": "#fff1c9", "none": "#fbdada"}


class ReviewDialog(Dialog):
    def __init__(self, conn, session, day=None, parent=None):
        super().__init__(parent)
        self.conn, self.session = conn, session
        self.day = day or clock.now().date()
        self.late = self.day < clock.now().date()
        self.setWindowTitle("每日核對")
        self.resize(900, 560)
        lay = QVBoxLayout(self)
        head = QLabel(f"{'⚠ 逾期補核對　' if self.late else ''}{self.day.isoformat()} 上課核對")
        head.setStyleSheet(f"background:{'#c0392b' if self.late else '#d9822b'};color:white;padding:10px;"
                           "font-size:18px;font-weight:bold;")
        lay.addWidget(head)
        note = QLabel("請確認今天所有課堂：未簽到的請補簽、標記缺席（扣堂）或補登請假。全部處理完才能簽核。\n"
                      "今天沒有簽核，之後要由管理員以上補核對，並列入月報。")
        note.setWordWrap(True)
        lay.addWidget(note)
        self.table = table(["時段", "學生", "老師", "教室", "學生", "老師", "狀況"])
        self.table.cellDoubleClicked.connect(self.open_row)
        lay.addWidget(self.table)
        self.summary = QLabel()
        lay.addWidget(self.summary)
        row = QHBoxLayout()
        b1 = QPushButton("開啟選取的課堂（補簽／請假）")
        b1.clicked.connect(lambda: self.open_row(self.table.currentRow(), 0))
        b2 = QPushButton("雙方都未到的課 → 全部標記缺席")
        b2.setProperty("kind", "danger")
        b2.clicked.connect(self.mark_all_absent)
        row.addWidget(b1)
        row.addWidget(b2)
        row.addStretch()
        later = QPushButton("稍後再核對")
        later.clicked.connect(self.reject)
        self.sign = QPushButton("確認無誤，簽核")
        self.sign.setProperty("kind", "primary")
        self.sign.clicked.connect(self.do_sign)
        row.addWidget(later)
        row.addWidget(self.sign)
        lay.addLayout(row)
        self.refresh()

    def refresh(self):
        self.items = review.day_overview(self.conn, self.day)
        self.table.setRowCount(len(self.items))
        for i, (r, c) in enumerate(self.items):
            vals = [r["start_time"], r["student"], r["teacher"], r["room"], "✔" if r["student_in"] else "—",
                    "✔" if r["teacher_in"] else "—", review.CATEGORY_LABELS[c]]
            for j, v in enumerate(vals):
                it = QTableWidgetItem(v)
                it.setBackground(QColor(CAT_COLORS[c]))
                it.setForeground(QColor("#1f2933"))       # 淺色底配深色字（午夜模式也看得清楚）
                self.table.setItem(i, j, it)
        left = len(review.unresolved(self.conn, self.day))
        self.summary.setText(f"共 {len(self.items)} 堂，尚未處理 {left} 堂" if self.items else "這天沒有課。")
        self.sign.setEnabled(left == 0)

    def open_row(self, row, _col):
        if 0 <= row < len(self.items):
            LessonDialog(self.conn, self.session, self.items[row][0]["id"], self).exec()
            self.refresh()

    def mark_all_absent(self):
        targets = [r for r, c in self.items if c == "none"]
        if not targets:
            alerts.info(self, "沒有雙方都未到的課")
            return
        names = "、".join(f"{r['start_time']} {r['student']}" for r in targets)
        reason = alerts.ask_reason(self, "標記缺席", f"以下 {len(targets)} 堂將標記為缺席並扣學生堂數：", names,
                                   default="未到也沒有事先請假")
        if reason is None:
            return
        for r in targets:
            if not alerts.run(self, review.mark_absent, self.conn, self.session, r["id"], reason=reason)[0]:
                break
        self.refresh()

    def do_sign(self):
        reason = None
        if self.late:
            reason, ok = QInputDialog.getText(self, "逾期補核對", "為什麼當天沒有核對？（會列入月報摘要）")
            if not ok:
                return
        pw = alerts.confirm_critical(self, "簽核", f"確認 {self.day.isoformat()} 的上課紀錄全部正確？",
                                     self.summary.text())
        if pw is None:
            return
        if alerts.run(self, review.sign_review, self.conn, self.session, self.day, pw, late_reason=reason,
                      success="已完成核對")[0]:
            self.accept()
