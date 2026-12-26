"""更新後第一次開啟：登入前顯示這次更新了什麼（v1.1.8）。每個版本只顯示一次。"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QFrame, QLabel, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout,
                               QWidget)

import scs
from scs import release_notes
from ui.util import Dialog


class WhatsNewDialog(Dialog):
    def __init__(self, notes, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"{scs.APP_SHORT} 已更新")
        self.setFixedWidth(440)
        v = QVBoxLayout(self)
        v.setContentsMargins(24, 20, 24, 20)
        v.setSpacing(12)
        h = QLabel(f"已更新到 {notes[0][0]}")
        h.setObjectName("h1")
        h.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        v.addWidget(h)
        body = QWidget()
        b = QVBoxLayout(body)
        b.setContentsMargins(0, 0, 0, 0)
        b.setSpacing(10)
        for version, items in notes:
            if len(notes) > 1:
                t = QLabel(version)
                t.setObjectName("muted")
                b.addWidget(t)
            for x in items:
                lab = QLabel(f"・{x}")
                lab.setTextFormat(Qt.PlainText)
                lab.setWordWrap(True)
                b.addWidget(lab)
        if len(notes) > 1:                       # 一次跨很多版：內容放進可捲動的區域，視窗不會太高
            sc = QScrollArea()
            sc.setObjectName("glassScroll")
            sc.setWidgetResizable(True)
            sc.setFrameShape(QFrame.NoFrame)
            sc.setWidget(body)
            sc.setMinimumHeight(280)
            v.addWidget(sc)
        else:
            v.addWidget(body, 1)
        v.addSpacing(6)
        ok = QPushButton("知道了")
        ok.setProperty("kind", "primary")
        ok.setDefault(True)
        ok.clicked.connect(self.accept)
        v.addWidget(ok)


def show_if_updated(conn):
    """有還沒看過的更新說明就顯示，之後記住。顯示失敗也不影響登入。"""
    notes = release_notes.unseen(conn, scs.__version__)
    if notes:
        WhatsNewDialog(notes).exec()
    if release_notes.get_setting(conn, release_notes.SEEN_KEY) != scs.__version__:
        release_notes.mark_seen(conn, scs.__version__)
