"""交接與待辦事項：職員之間的留言與待辦。任何人都能寫、標記完成；刪除限本人或管理員以上。

v1.1.5：每筆有分類（課程調動、顧客服務、維修工程、店面事務、特殊事件、其他），可以指定由某位同事處理；
上方可依分類篩選、只看「指定給我」的事項。
"""
import sqlite3

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton,
                               QScrollArea, QVBoxLayout, QWidget)

from scs.services import handover
from ui import alerts
from ui.util import Dialog, clear_layout


def category_combo(current="other"):
    c = QComboBox()
    for key, name, color in handover.CATEGORIES:
        c.addItem(f"● {name}", key)
        c.setItemData(c.count() - 1, color, Qt.ForegroundRole)
    c.setCurrentIndex(max(0, c.findData(current)))
    return c


def assignee_combo(conn, current=None):
    c = QComboBox()
    c.addItem("不指定", None)
    for u in handover.assignable_users(conn):
        c.addItem(u["display_name"], u["id"])
    i = c.findData(current)
    c.setCurrentIndex(i if i >= 0 else 0)
    return c


def category_pill(category):
    color = handover.CATEGORY_COLORS.get(category, "#8e8e93")
    lab = QLabel(handover.CATEGORY_LABELS.get(category, "其他"))
    lab.setStyleSheet(f"background:{color};color:white;border-radius:9px;padding:2px 10px;font-weight:bold;")
    return lab


class EditDialog(Dialog):
    def __init__(self, text, parent=None):
        super().__init__(parent)
        self.setWindowTitle("修改事項")
        self.setMinimumWidth(480)
        v = QVBoxLayout(self)
        self.editor = QPlainTextEdit(text)
        self.editor.setMinimumHeight(140)
        v.addWidget(self.editor)
        row = QHBoxLayout()
        row.addStretch()
        c, ok = QPushButton("取消"), QPushButton("儲存")
        ok.setProperty("kind", "primary")
        c.clicked.connect(self.reject)
        ok.clicked.connect(self.accept)
        row.addWidget(c)
        row.addWidget(ok)
        v.addLayout(row)


class HandoverPage(QWidget):
    changed = Signal()

    def __init__(self, conn, get_session):
        super().__init__()
        self.conn, self.get_session = conn, get_session
        self.filter_category = None
        self.only_mine = False
        lay = QVBoxLayout(self)
        h = QLabel("交接與待辦事項")
        h.setObjectName("h1")
        lay.addWidget(h)
        tip = QLabel("寫下需要交接給下一班、或還沒處理完的事情，選好分類、可以指定由誰處理。"
                     "完成後打勾；已完成的事項保留 7 天。")
        tip.setObjectName("muted")
        tip.setWordWrap(True)
        lay.addWidget(tip)
        self.editor = QPlainTextEdit()
        self.editor.setPlaceholderText("輸入任意內容，例如：王小明媽媽下午會來補繳 2 期，收據已開好放在抽屜。")
        self.editor.setFixedHeight(80)
        lay.addWidget(self.editor)
        row = QHBoxLayout()
        row.addWidget(QLabel("分類"))
        self.new_category = category_combo()
        row.addWidget(self.new_category)
        row.addSpacing(12)
        row.addWidget(QLabel("交給"))
        self.new_assignee = assignee_combo(conn)
        row.addWidget(self.new_assignee)
        row.addStretch()
        add = QPushButton("＋ 新增事項")
        add.setProperty("kind", "primary")
        add.clicked.connect(self.add)
        row.addWidget(add)
        lay.addLayout(row)

        self.filter_row = QHBoxLayout()
        lay.addLayout(self.filter_row)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        self.list_lay = QVBoxLayout(body)
        scroll.setWidget(body)
        lay.addWidget(scroll, 1)
        self.refresh()

    # ----- 篩選列 -----
    def build_filters(self, all_notes):
        clear_layout(self.filter_row)
        me = self.get_session().user_id
        open_notes = [n for n in all_notes if n["done_at"] is None]
        counts = {}
        for n in open_notes:
            counts[n["category"]] = counts.get(n["category"], 0) + 1
        items = [(None, f"全部（{len(open_notes)}）", "#0a84ff")]
        items += [(k, f"{name}（{counts.get(k, 0)}）", color) for k, name, color in handover.CATEGORIES]
        for key, text, color in items:
            b = QPushButton(text)
            b.setCheckable(True)
            b.setChecked(key == self.filter_category)
            b.setStyleSheet(f"QPushButton{{border-radius:13px;padding:4px 12px;}}"
                            f"QPushButton:checked{{background:{color};color:white;border-color:{color};}}")
            b.clicked.connect(lambda _=False, k=key: self.set_filter(k))
            self.filter_row.addWidget(b)
        self.filter_row.addStretch()
        mine = sum(1 for n in open_notes if n["assignee_id"] == me)
        cb = QCheckBox(f"只看指定給我的（{mine}）")
        cb.setChecked(self.only_mine)
        cb.toggled.connect(self.set_only_mine)
        self.filter_row.addWidget(cb)
        self.mine_box = cb

    def set_filter(self, key):
        self.filter_category = key
        QTimer.singleShot(0, self.refresh)

    def set_only_mine(self, on):
        self.only_mine = on
        QTimer.singleShot(0, self.refresh)

    def reload_assignees(self):
        """有人改名、新增或停用帳號時，上方「交給」的名單跟著更新；已經選好的人不變。"""
        c, chosen = self.new_assignee, self.new_assignee.currentData()
        c.clear()
        fresh = assignee_combo(self.conn, chosen)
        for i in range(fresh.count()):
            c.addItem(fresh.itemText(i), fresh.itemData(i))
        c.setCurrentIndex(fresh.currentIndex())

    # ----- 清單 -----
    def refresh(self):
        try:
            all_notes = handover.list_notes(self.conn)
        except sqlite3.ProgrammingError:          # 資料庫已關閉（程式結束中），延後的重新整理晚到一步
            return
        self.build_filters(all_notes)
        self.reload_assignees()
        clear_layout(self.list_lay)
        s = self.get_session()
        notes = [n for n in all_notes
                 if (self.filter_category is None or n["category"] == self.filter_category)
                 and (not self.only_mine or n["assignee_id"] == s.user_id)]
        self.shown = notes
        if not notes:
            self.list_lay.addWidget(QLabel("目前沒有符合的事項。" if all_notes else "目前沒有交接事項。"))
        for n in notes:
            self.list_lay.addWidget(self.note_card(n, s))
        self.list_lay.addStretch()

    def note_card(self, n, s):
        f = QFrame()
        f.setObjectName("card")
        done = n["done_at"] is not None
        color = handover.CATEGORY_COLORS.get(n["category"], "#8e8e93")
        if not done:
            f.setStyleSheet(f"QFrame#card {{ border-left: 5px solid {color}; }}")
        v = QVBoxLayout(f)
        top = QHBoxLayout()
        cb = QCheckBox("已完成" if done else "完成")
        cb.setChecked(done)
        cb.toggled.connect(lambda on, nid=n["id"]: self.toggle(nid, on))
        top.addWidget(cb)
        top.addWidget(category_pill(n["category"]))
        mine = n["assignee_id"] is not None and n["assignee_id"] == s.user_id
        if n["assignee"]:
            who = QLabel(f"👤 交給 {n['assignee']}" + ("（我）" if mine else ""))
            who.setStyleSheet("font-weight:bold;" + ("color:#ff9500;" if mine and not done else ""))
            top.addWidget(who)
        meta = f"{n['author']}　{n['created_at'][:16]}"
        if done:
            meta += f"　｜　{n['done_name']} 於 {n['done_at'][5:16]} 完成"
        m = QLabel(meta)
        m.setObjectName("muted")
        top.addWidget(m)
        top.addStretch()
        if not done:
            cat = category_combo(n["category"])
            cat.setToolTip("改分類")
            cat.activated.connect(lambda _i, nid=n["id"], w=cat: self.change_note(nid, category=w.currentData()))
            top.addWidget(cat)
            who_c = assignee_combo(self.conn, n["assignee_id"])
            who_c.setToolTip("改由誰處理")
            who_c.activated.connect(
                lambda _i, nid=n["id"], w=who_c: self.change_note(nid, assignee_id=w.currentData()))
            top.addWidget(who_c)
        if handover.can_edit(s, n):
            if not done:
                e = QPushButton("修改")
                e.clicked.connect(lambda _=False, nid=n["id"], t=n["content"]: self.edit(nid, t))
                top.addWidget(e)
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
        return f

    def add(self):
        if alerts.run(self, handover.add_note, self.conn, self.get_session(), self.editor.toPlainText(),
                      self.new_category.currentData(), self.new_assignee.currentData(),
                      success="已新增事項")[0]:
            self.editor.clear()
            self.refresh()
            self.changed.emit()

    def change_note(self, note_id, **changes):
        if alerts.run(self, handover.update_note, self.conn, self.get_session(), note_id, **changes)[0]:
            QTimer.singleShot(0, self.refresh)
            self.changed.emit()

    def edit(self, note_id, text):
        """直接改文字；沒存成功（例如清空了）時視窗留著，打好的字不會不見。"""
        d = EditDialog(text, self)
        while d.exec() == EditDialog.Accepted:
            if alerts.run(self, handover.update_note, self.conn, self.get_session(), note_id,
                          content=d.editor.toPlainText(), success="已修改")[0]:
                self.refresh()
                self.changed.emit()
                return

    def toggle(self, note_id, done):
        alerts.run(self, handover.set_done, self.conn, self.get_session(), note_id, done)
        QTimer.singleShot(0, self.refresh)      # 不在核取方塊自己的訊號裡刪掉它
        self.changed.emit()

    def delete(self, note_id):
        if alerts.confirm(self, "刪除交接事項", "確定刪除這筆交接事項？"):
            alerts.run(self, handover.delete_note, self.conn, self.get_session(), note_id, success="已刪除")
            self.refresh()
            self.changed.emit()
