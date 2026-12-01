"""交接事項：職員之間的留言與待辦。任何人都能寫、標記完成；刪除限本人或管理員以上。"""
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QCheckBox, QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QScrollArea,
                               QVBoxLayout, QWidget)

from scs.services import handover
from ui import alerts
from ui.util import clear_layout


class HandoverPage(QWidget):
    changed = Signal()

    def __init__(self, conn, get_session):
        super().__init__()
        self.conn, self.get_session = conn, get_session
        lay = QVBoxLayout(self)
        h = QLabel("交接事項")
        h.setObjectName("h1")
        lay.addWidget(h)
        tip = QLabel("寫下需要交接給下一班、或還沒處理完的事情。完成後打勾；已完成的事項保留 7 天。")
        tip.setObjectName("muted")
        lay.addWidget(tip)
        self.editor = QPlainTextEdit()
        self.editor.setPlaceholderText("輸入任意內容，例如：王小明媽媽下午會來補繳 2 期，收據已開好放在抽屜。")
        self.editor.setFixedHeight(90)
        lay.addWidget(self.editor)
        row = QHBoxLayout()
        row.addStretch()
        add = QPushButton("＋ 新增交接事項")
        add.setProperty("kind", "primary")
        add.clicked.connect(self.add)
        row.addWidget(add)
        lay.addLayout(row)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        self.list_lay = QVBoxLayout(body)
        scroll.setWidget(body)
        lay.addWidget(scroll, 1)
        self.refresh()

    def refresh(self):
        clear_layout(self.list_lay)
        notes = handover.list_notes(self.conn)
        if not notes:
            self.list_lay.addWidget(QLabel("目前沒有交接事項。"))
        s = self.get_session()
        for n in notes:
            f = QFrame()
            f.setObjectName("card")
            done = n["done_at"] is not None
            if not done:
                f.setStyleSheet("QFrame#card { border-left: 5px solid #d9822b; }")
            v = QVBoxLayout(f)
            top = QHBoxLayout()
            cb = QCheckBox("已完成" if done else "完成")
            cb.setChecked(done)
            cb.toggled.connect(lambda on, nid=n["id"]: self.toggle(nid, on))
            top.addWidget(cb)
            meta = f"{n['author']}　{n['created_at'][:16]}"
            if done:
                meta += f"　｜　{n['done_name']} 於 {n['done_at'][5:16]} 完成"
            m = QLabel(meta)
            m.setObjectName("muted")
            top.addWidget(m)
            top.addStretch()
            if n["created_by"] == s.user_id or s.can("settings"):
                d = QPushButton("刪除")
                d.clicked.connect(lambda _=False, nid=n["id"]: self.delete(nid))
                top.addWidget(d)
            v.addLayout(top)
            text = QLabel(n["content"])
            text.setWordWrap(True)
            text.setTextInteractionFlags(Qt.TextSelectableByMouse)
            if done:
                text.setStyleSheet("color:#888; text-decoration: line-through;")
            v.addWidget(text)
            self.list_lay.addWidget(f)
        self.list_lay.addStretch()

    def add(self):
        if alerts.run(self, handover.add_note, self.conn, self.get_session(), self.editor.toPlainText(),
                      success="已新增交接事項")[0]:
            self.editor.clear()
            self.refresh()
            self.changed.emit()

    def toggle(self, note_id, done):
        alerts.run(self, handover.set_done, self.conn, self.get_session(), note_id, done)
        QTimer.singleShot(0, self.refresh)      # 不在核取方塊自己的訊號裡刪掉它
        self.changed.emit()

    def delete(self, note_id):
        if alerts.confirm(self, "刪除交接事項", "確定刪除這筆交接事項？"):
            alerts.run(self, handover.delete_note, self.conn, self.get_session(), note_id, success="已刪除")
            self.refresh()
            self.changed.emit()
