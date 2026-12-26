"""異動後的「是否已通知學生與老師」確認清單（需求 3）。系統不會自動發送訊息。"""
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QCheckBox, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout)

from scs.services import lessons
from ui import alerts
from ui.util import Dialog


def mask(phone):
    p = phone or ""
    return p[:4] + "-xxx-" + p[-3:] if len(p) >= 8 else p


class NotifyDialog(Dialog):
    def __init__(self, conn, session, lesson_id=None, parent=None):
        super().__init__(parent)
        self.conn, self.session = conn, session
        self.setWindowTitle("請通知學生與老師")
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        head = QLabel("⚠ 此異動會影響以下人員，請通知後逐一勾選「已通知」，以免白跑一趟。")
        head.setWordWrap(True)
        head.setStyleSheet("background:#d9822b;color:white;padding:10px;font-weight:bold;")
        lay.addWidget(head)
        items = [n for n in lessons.pending_notifications(conn) if lesson_id is None or n["lesson_id"] == lesson_id]
        if not items:
            lay.addWidget(QLabel("沒有待通知的項目。"))
        for n in items:
            card = QFrame()
            card.setObjectName("card")
            cl = QVBoxLayout(card)
            who = (f"學生 {n['student']}（{mask(n['student_phone'])}）" if n["target"] == "student"
                   else f"老師 {n['teacher']}（{mask(n['teacher_phone'])}）")
            cl.addWidget(QLabel(f"<b>{who}</b>"))
            msg = QLabel(n["message"])
            msg.setWordWrap(True)
            cl.addWidget(msg)
            row = QHBoxLayout()
            copy = QPushButton("複製通知文字")
            copy.clicked.connect(lambda _=False, m=n["message"]: (QGuiApplication.clipboard().setText(m),
                                                                  alerts.info(self, "已複製，可貼到 LINE")))
            done = QCheckBox("已通知")
            done.toggled.connect(lambda checked, nid=n["id"], cb=done: self.mark(nid, cb) if checked else None)
            row.addWidget(copy)
            row.addStretch()
            row.addWidget(done)
            cl.addLayout(row)
            lay.addWidget(card)
        foot = QLabel("未勾選的項目會保留在首頁「待通知」清單。")
        foot.setObjectName("muted")
        lay.addWidget(foot)
        close = QPushButton("關閉")
        close.clicked.connect(self.accept)
        lay.addWidget(close)

    def mark(self, nid, cb):
        ok, _ = alerts.run(self, lessons.mark_notified, self.conn, self.session, nid)
        if ok:
            cb.setEnabled(False)
        else:
            cb.setChecked(False)
