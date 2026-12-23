"""首頁：今日課堂、待通知、待核准延長、即將作廢、系統狀態。

v1.1.4：整頁可捲動、每張卡片內容多時只列前幾筆並顯示「還有幾筆」、延長申請改成可勾選的批次核准清單。
"""
import html

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QPushButton,
                               QScrollArea, QSizePolicy, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from scs import clock, guard
from scs.services import admin, enrollments, handover, leave, lessons, people, rentals, review
from ui import alerts
from ui.notify_dialog import NotifyDialog
from ui.review_dialog import ReviewDialog


def setup_missing(conn):
    """排課前必須先有的資料；全部齊全回傳空清單。"""
    q = lambda sql: conn.execute(sql).fetchone()[0]
    missing = []
    if q("SELECT COUNT(*) FROM rooms WHERE is_active = 1") == 0:
        missing.append("新增教室（系統管理 → 教室與時段，限管理員以上）")
    if q("SELECT COUNT(*) FROM teachers WHERE archived_at IS NULL") == 0:
        missing.append("新增老師並設定可教課程（老師頁）")
    if q("SELECT COUNT(*) FROM students WHERE archived_at IS NULL") == 0:
        missing.append("新增學生（學生頁）")
    if q("SELECT COUNT(*) FROM enrollments WHERE is_active = 1") == 0:
        missing.append("為學生報名課程（學生頁 → 報名課程）")
    if q("SELECT COUNT(*) FROM payments") == 0:
        missing.append("登記繳費（學生頁 → 繳費）")
    return missing


def card(title):
    f = QFrame()
    f.setObjectName("card")
    f.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)     # 內容多時卡片長高，不會被擠扁
    v = QVBoxLayout(f)
    v.setContentsMargins(16, 14, 16, 14)
    v.setSpacing(6)
    t = QLabel(f"<b>{title}</b>")
    t.setObjectName("cardTitle")
    v.addWidget(t)
    return f, v


def more_label(v, shown, total):
    """清單只顯示前幾筆時，告訴使用者還有幾筆（v1.1.4，原本直接截掉、看起來像全部）。"""
    if total > shown:
        lab = QLabel(f"…還有 {total - shown} 筆")
        lab.setObjectName("muted")
        v.addWidget(lab)


def wrap_label(text):
    lab = QLabel(text)
    lab.setWordWrap(True)
    return lab


class Dashboard(QWidget):
    changed = Signal()

    def __init__(self, conn, get_session):
        super().__init__()
        self.conn, self.get_session = conn, get_session
        self.outer = QVBoxLayout(self)
        self.outer.setContentsMargins(0, 0, 0, 0)
        # v1.1.4：整頁可以捲動。原本待核准的申請很多時，所有卡片會被擠在一起、文字重疊
        self.scroll = QScrollArea()
        self.scroll.setObjectName("glassScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.outer.addWidget(self.scroll)
        self.body = None
        self.refresh()

    def refresh(self):
        pos = self.scroll.verticalScrollBar().value()
        if self.body:
            old = self.scroll.takeWidget()
            old.deleteLater()
        self.body = QWidget()
        self.body.setObjectName("dashBody")
        self.scroll.setWidget(self.body)
        g = QGridLayout(self.body)
        g.setSpacing(14)
        g.setContentsMargins(4, 4, 12, 4)
        g.setColumnStretch(0, 1)
        g.setColumnStretch(1, 1)
        g.setAlignment(Qt.AlignTop)
        now = clock.now()
        today = now.date()
        s = self.get_session()

        # 開始使用（基本資料不齊時才顯示）
        row0 = 0
        missing = setup_missing(self.conn)
        if missing:
            c, v = card("開始使用：排課前請先完成以下設定")
            c.setStyleSheet("QFrame#card { border: 2px solid #d9822b; }")
            for m in missing:
                v.addWidget(QLabel("☐ " + m))
            if s.can("room_manage") and "教室" in missing[0]:
                b = QPushButton("前往新增教室")
                b.setProperty("kind", "primary")
                b.clicked.connect(lambda: self.window().goto_admin_tab("教室與時段"))
                v.addWidget(b)
            g.addWidget(c, 0, 0, 1, 2)
            row0 = 1

        from scs.services import report_lock
        if not missing and not report_lock.is_set(self.conn):
            c, v = card("🔒 報表還不能加密")
            c.setStyleSheet("QFrame#card { border: 2px solid #d9822b; }")
            v.addWidget(QLabel("月報 PDF 會用最高管理員的登入密碼加密：請最高管理員登入一次，"
                               "之後才能匯出月報，每月自動總表也會等到那時候才補做。"))
            g.addWidget(c, row0, 0, 1, 2)
            row0 += 1

        # 退款申請（v1.1.8）：少見又麻煩的狀況，有待核准的才顯示，放在最上面；只有最高管理員能核准
        pr = enrollments.pending_refunds(self.conn)
        self.refund_table = None
        if pr:
            c, v = card(f"退款申請（{len(pr)} 筆等最高管理員核准）")
            c.setStyleSheet("QFrame#card { border: 2px solid #d9822b; }")
            can = s.can("refund_decide")
            self.refund_table = self.request_table(
                ["", "學生", "課程", "原繳金額", "退款金額", "原因", "核准後", "申請人", "申請時間"], 5,
                [(x["id"], (x["student"], people.course_label(self.conn, x["course_type_id"]), f"NT${x['paid_amount']:,}",
                            f"NT${x['amount']:,}", x["reason"], "刪除報名" if x["close_enrollment"] else "保留報名",
                            x["requested_by_name"], x["requested_at"][5:16])) for x in pr], can)
            v.addWidget(self.refund_table)
            if can:
                self.decide_buttons(v, self.refund_table, self.decide_refunds)
            else:
                v.addWidget(QLabel("（只有最高管理員可以核准，核准前一切照舊）"))
            g.addWidget(c, row0, 0, 1, 2)
            row0 += 1

        # 今日課堂
        c, v = card(f"今日課堂（{today.isoformat()}）")
        items = review.day_overview(self.conn, today)
        counts = {}
        for _, cat in items:
            counts[cat] = counts.get(cat, 0) + 1
        v.addWidget(QLabel(f"共 {len(items)} 堂　" + "　".join(f"{review.CATEGORY_LABELS[k]} {n}"
                                                             for k, n in counts.items())))
        for r, cat in items[:12]:
            v.addWidget(wrap_label(f"{r['start_time']}　{r['student']}　{r['teacher']}　{r['room']}　"
                                   f"<span style='color:#667'>{review.CATEGORY_LABELS[cat]}</span>"))
        more_label(v, 12, len(items))
        status = "✅ 今日已核對" if review.is_reviewed(self.conn, today) else "尚未核對（21:00 會自動提醒）"
        row = QHBoxLayout()
        row.addWidget(QLabel(status))
        b = QPushButton("開啟今日核對")
        b.clicked.connect(self.open_review)
        row.addWidget(b)
        v.addLayout(row)
        v.addStretch()
        g.addWidget(c, row0, 0, 2, 1)

        # 待通知
        c, v = card("待通知學生／老師")
        pend = lessons.pending_notifications(self.conn)
        v.addWidget(QLabel(f"{len(pend)} 則尚未確認通知" if pend else "沒有待通知的項目"))
        for n in pend[:5]:
            lab = QLabel(n["message"])
            lab.setWordWrap(True)
            lab.setObjectName("muted")
            v.addWidget(lab)
        more_label(v, 5, len(pend))
        if pend:
            b = QPushButton("開啟通知清單")
            b.setProperty("kind", "primary")
            b.clicked.connect(lambda: (NotifyDialog(self.conn, self.get_session(), None, self).exec(), self.refresh()))
            v.addWidget(b)
        v.addStretch()
        g.addWidget(c, row0, 1)

        # 即將作廢
        c, v = card("即將到期、還有未排課的堂數（14 天內）")
        exp = admin.expiring_soon(self.conn, today)
        if not exp:
            v.addWidget(QLabel("沒有"))
        for x in exp[:8]:
            v.addWidget(wrap_label(f"{x['student']}　到期日 {x['valid_until'].isoformat()}　尚有 {x['unscheduled']} 堂未排"))
        more_label(v, 8, len(exp))
        v.addStretch()
        g.addWidget(c, row0 + 1, 1)

        # 延長申請（v1.1.4：可捲動的勾選清單，勾選多筆一次核准／駁回，密碼只輸入一次）
        pe = leave.pending_extensions(self.conn)
        c, v = card(f"延長時間申請（{len(pe)} 筆待核准）" if pe else "延長時間申請")
        self.ext_table = None
        if not pe:
            v.addWidget(QLabel("沒有待核准的申請"))
        else:
            v.addWidget(self.extension_table(pe, s.can("extension_decide")))
            if s.can("extension_decide"):
                self.decide_buttons(v, self.ext_table, self.decide_checked)
            else:
                v.addWidget(QLabel("（需由管理員以上核准）"))
        g.addWidget(c, row0 + 2, 0)

        # 系統狀態
        c, v = card("系統狀態")
        st = guard.status(self.conn, now)
        lab = QLabel("授權有效" if st.license.ok else st.license.message)   # 不顯示授權到期倒數
        lab.setWordWrap(True)
        if st.license.ended:
            import scs
            lab.setStyleSheet(f"color:{scs.RED};font-weight:bold;")
        v.addWidget(lab)
        from scs import license as lic
        if st.license.state in (lic.MISSING, lic.INVALID, lic.WRONG_MACHINE, lic.OLD):
            v.addWidget(QLabel("請向開發者取得「門市名稱＋授權金鑰」，由最高管理員到「系統管理 → 授權」輸入。"))
        if st.license.state == lic.CLOCK_ROLLBACK and s.can("unlock"):
            b = QPushButton("電腦時間已校正，解除鎖定")
            b.setProperty("kind", "primary")
            b.clicked.connect(self.unlock_clock)
            v.addWidget(b)
        from scs import backup
        bs = backup.status(self.conn, now)
        bl = QLabel(f"上次備份：{bs['last_at'][:16] if bs['last_at'] else '尚未備份'}"
                    + (f"　⚠ {bs['error']}" if bs["error"] else ""))
        if bs["stale"] or bs["error"]:
            bl.setStyleSheet("color:#d9822b;")
        bl.setWordWrap(True)
        v.addWidget(bl)
        for r in st.reasons():
            lab = QLabel("⚠ " + r)
            lab.setWordWrap(True)
            lab.setStyleSheet("color:#c0392b;")
            v.addWidget(lab)
        if st.overdue_days:                    # 只提醒，不影響使用（v1.1.7 起不再唯讀）
            shown = "、".join(st.overdue_days[:5]) + (f" 等 {len(st.overdue_days)} 天" if len(st.overdue_days) > 5 else "")
            lab = QLabel(f"⚠ 還沒完成每日核對：{shown}" + ("" if s.can("unlock") else "（請管理員補核對）"))
            lab.setWordWrap(True)
            lab.setStyleSheet("color:#d9822b;")
            v.addWidget(lab)
        if st.overdue_days and s.can("unlock"):
            for d in st.overdue_days[:5]:
                row = QHBoxLayout()
                b = QPushButton(f"處理 {d} 逾期核對")
                b.setProperty("kind", "danger")
                b.clicked.connect(lambda _=False, d=d: self.open_review(clock.parse_date(d)))
                row.addWidget(b)
                e = QPushButton("這天公休／停電（豁免）")
                e.clicked.connect(lambda _=False, d=d: self.exempt(clock.parse_date(d)))
                row.addWidget(e)
                v.addLayout(row)
            more_label(v, 5, len(st.overdue_days))
        v.addStretch()
        g.addWidget(c, row0 + 2, 1)

        # 交接事項
        c, v = card("交接與待辦（未完成）")
        me = self.get_session().user_id
        notes = [n for n in handover.list_notes(self.conn, 0, now) if n["done_at"] is None]
        notes.sort(key=lambda n: n["assignee_id"] != me)              # 指定給我的排前面
        if not notes:
            v.addWidget(QLabel("沒有未完成的交接事項"))
        for n in notes[:5]:
            color = handover.CATEGORY_COLORS.get(n["category"], "#8e8e93")
            to = (f"　<b style='color:#ff9500'>👤 {n['assignee']}{'（我）' if n['assignee_id'] == me else ''}</b>"
                  if n["assignee"] else "")
            cat = handover.CATEGORY_LABELS.get(n["category"], "其他")
            text = html.escape(n["content"][:60]) + ("…" if len(n["content"]) > 60 else "")
            lab = QLabel(f"<span style='color:{color}'>●</span> <b>{cat}</b>　{text}{to}"
                         f"　<span style='color:#667'>（{n['author']} {n['created_at'][5:16]}）</span>")
            lab.setWordWrap(True)
            v.addWidget(lab)
        more_label(v, 5, len(notes))
        b = QPushButton("前往交接事項")
        b.clicked.connect(lambda: self.goto("交接事項"))
        v.addWidget(b)
        v.addStretch()
        g.addWidget(c, row0 + 3, 0)

        # 今日團室租借
        c, v = card(f"今日團室租借（{today.isoformat()}）")
        rent = rentals.rentals_between(self.conn, today, today)
        if not rent:
            v.addWidget(QLabel("今天沒有租借"))
        for x in rent[:8]:
            v.addWidget(wrap_label(f"{x['start_time']}–{rentals.end_time(x['start_time'], x['hours'])}　{x['room']}　"
                                   f"{x['renter_name']}　<span style='color:#667'>{rentals.ATTENDED_LABELS[x['attended']]}</span>"))
        more_label(v, 8, len(rent))
        b = QPushButton("開啟租借清單")
        b.clicked.connect(self.open_rentals)
        v.addWidget(b)
        v.addStretch()
        g.addWidget(c, row0 + 3, 1)
        if pos:                         # 重新整理（例如核准完申請）後停在原本捲到的位置
            from PySide6.QtCore import QTimer
            QTimer.singleShot(0, lambda: self.scroll.verticalScrollBar().setValue(pos))

    def open_rentals(self):
        from ui.rentals_page import open_rentals_dialog
        open_rentals_dialog(self.conn, self.get_session, self)
        self.refresh()

    def unlock_clock(self):
        from scs import license as lic
        pw = alerts.confirm_critical(
            self, "解除時間倒退鎖定", f"請先確認電腦目前的日期時間正確：{clock.ts(clock.now())[:16]}",
            "電腦曾被設成錯誤（例如未來）的時間又改回來時，系統會以為時間被調回而變成唯讀。"
            "確認時間正確後輸入您的登入密碼即可解除；會留下稽核紀錄。")
        if pw is not None and alerts.run(self, lic.unlock_clock, self.conn, self.get_session(), pw,
                                         success="已解除時間倒退鎖定")[0]:
            self.refresh()
            self.changed.emit()

    def goto(self, page):
        win = self.window()
        names = win.page_names() if hasattr(win, "page_names") else []
        for i, name in enumerate(names):
            if name == page:
                win.nav.setCurrentRow(i)

    def open_review(self, day=None):
        win = self.window()
        if hasattr(win, "open_review"):      # 統一由主視窗開啟，避免同時出現兩個核對視窗
            win.open_review(day)
        else:
            ReviewDialog(self.conn, self.get_session(), day, self).exec()
        self.refresh()
        self.changed.emit()

    def exempt(self, day):
        from PySide6.QtWidgets import QInputDialog
        reason, ok = QInputDialog.getText(self, "豁免核對", f"{day.isoformat()} 沒有營業的原因（例如：颱風停班停課、停電）：")
        if not ok:
            return
        pw = alerts.confirm_critical(self, "豁免核對", f"把 {day.isoformat()} 標記為公休／停電？",
                                     "當天還沒處理的課會一併取消（堂數退回學生），並列入月報摘要。")
        if pw is not None and alerts.run(self, review.exempt_day, self.conn, self.get_session(), day, reason, pw,
                                         success="已豁免")[0]:
            self.refresh()
            self.changed.emit()

    EXT_VISIBLE_ROWS = 6

    def extension_table(self, pe, can_decide):
        self.ext_table = self.request_table(
            ["", "學生", "延長", "原因", "申請人", "申請時間"], 3,
            [(x["id"], (x["student"], f"{x['days']} 天", x["reason"], x["requested_by_name"], x["requested_at"][5:16]))
             for x in pe], can_decide)
        return self.ext_table

    def request_table(self, headers, stretch, rows, can_decide):
        """申請清單（延長、退款共用）：第一欄勾選，點一列就勾選。rows：[(申請 id, (其他欄…))]"""
        t = QTableWidget(len(rows), len(headers))
        t.setHorizontalHeaderLabels(headers)
        t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        t.setSelectionMode(QAbstractItemView.NoSelection)
        t.verticalHeader().setVisible(False)
        t.setWordWrap(False)
        hh = t.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(stretch, QHeaderView.Stretch)
        for i, (rid, vals) in enumerate(rows):
            ck = QTableWidgetItem()
            if can_decide:
                # 不設 ItemIsUserCheckable：由 toggle_row 統一切換，否則正好點到勾選框會切換兩次（等於沒勾）
                ck.setFlags(Qt.ItemIsEnabled)
                ck.setCheckState(Qt.Unchecked)
            ck.setData(Qt.UserRole, rid)
            t.setItem(i, 0, ck)
            for j, val in enumerate(vals, start=1):
                it = QTableWidgetItem(val)
                it.setToolTip(val)
                t.setItem(i, j, it)
        if can_decide:
            t.cellClicked.connect(lambda r, _c: self.toggle_row(r, t))
        n = min(len(rows), self.EXT_VISIBLE_ROWS)
        t.resizeRowsToContents()
        h = t.horizontalHeader().height() + sum(t.rowHeight(i) for i in range(n)) + 4
        t.setFixedHeight(h)                   # 最多顯示 6 筆，其餘在表格裡捲動，不會把首頁撐開
        return t

    def decide_buttons(self, v, t, decide):
        row = QHBoxLayout()
        for text, on in (("全選", True), ("全不選", False)):
            b = QPushButton(text)
            b.clicked.connect(lambda _=False, on=on: self.check_all(on, t))
            row.addWidget(b)
        row.addStretch()
        for text, ok, kind in (("核准勾選的申請", True, "primary"), ("駁回勾選的申請", False, None)):
            b = QPushButton(text)
            if kind:
                b.setProperty("kind", kind)
            b.clicked.connect(lambda _=False, ok=ok: decide(ok))
            row.addWidget(b)
        v.addLayout(row)

    def toggle_row(self, r, t=None):
        t = t or self.ext_table
        it = t.item(r, 0) if t else None
        if it:
            it.setCheckState(Qt.Unchecked if it.checkState() == Qt.Checked else Qt.Checked)

    def check_all(self, on, t=None):
        t = t or self.ext_table
        for i in range(t.rowCount() if t else 0):
            t.item(i, 0).setCheckState(Qt.Checked if on else Qt.Unchecked)

    @staticmethod
    def checked_ids(t):
        return [t.item(i, 0).data(Qt.UserRole) for i in range(t.rowCount())
                if t.item(i, 0).checkState() == Qt.Checked] if t else []

    def checked_extensions(self):
        return self.checked_ids(self.ext_table)

    def decide_refunds(self, approve):
        ids = self.checked_ids(self.refund_table)
        if not ids:
            alerts.error(self, "請先勾選要處理的申請")
            return
        verb = "核准" if approve else "駁回"
        chosen = [x for x in enrollments.pending_refunds(self.conn) if x["id"] in ids]
        lines = [f"・{x['student']}　{people.course_label(self.conn, x['course_type_id'])}　NT${x['amount']:,}（{x['reason']}）"
                 for x in chosen]
        n = sum(enrollments.future_lessons(self.conn, x["payment_id"]) for x in chosen) if approve else 0
        after = (f"\n\n合計退款 NT${sum(x['amount'] for x in chosen):,}。核准後剩下的堂數不能再用"
                 + (f"，並取消 {n} 堂還沒上的課（會列入待通知）" if n else "") + "，核准後不能復原。") if approve else ""
        pw = alerts.confirm_critical(self, f"{verb}退款", f"確定{verb}勾選的 {len(ids)} 筆退款申請？",
                                     "\n".join(lines) + after)
        if pw is not None and alerts.run(self, enrollments.decide_refunds, self.conn, self.get_session(), ids, approve,
                                         pw, success=f"已{verb} {len(ids)} 筆退款")[0]:
            self.refresh()
            self.changed.emit()

    def decide_checked(self, approve):
        ids = self.checked_extensions()
        if not ids:
            alerts.error(self, "請先勾選要處理的申請")
            return
        verb = "核准" if approve else "駁回"
        pw = alerts.confirm_critical(self, f"{verb}延長", f"確定{verb}勾選的 {len(ids)} 筆到期日延長申請？",
                                     "每一筆都會各自留下稽核紀錄。")
        if pw is not None and alerts.run(self, leave.decide_extensions, self.conn, self.get_session(), ids, approve,
                                         pw, success=f"已{verb} {len(ids)} 筆")[0]:
            self.refresh()
            self.changed.emit()

    def decide(self, xid, approve):
        pw = alerts.confirm_critical(self, "核准延長" if approve else "駁回延長",
                                     "確定" + ("核准" if approve else "駁回") + "這筆到期日延長申請？")
        if pw is not None and alerts.run(self, leave.decide_extension, self.conn, self.get_session(), xid, approve, pw,
                                         success="已處理")[0]:
            self.refresh()
