"""首頁：今日課堂、待通知、待核准延長、即將作廢、系統狀態。"""
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from scs import clock, guard
from scs.services import admin, handover, leave, lessons, rentals, review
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
    v = QVBoxLayout(f)
    t = QLabel(f"<b>{title}</b>")
    t.setStyleSheet("font-size:16px;")
    v.addWidget(t)
    return f, v


class Dashboard(QWidget):
    changed = Signal()

    def __init__(self, conn, get_session):
        super().__init__()
        self.conn, self.get_session = conn, get_session
        self.outer = QVBoxLayout(self)
        self.body = None
        self.refresh()

    def refresh(self):
        if self.body:
            self.outer.removeWidget(self.body)
            self.body.setParent(None)
            self.body.deleteLater()
        self.body = QWidget()
        self.outer.addWidget(self.body)
        g = QGridLayout(self.body)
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

        # 今日課堂
        c, v = card(f"今日課堂（{today.isoformat()}）")
        items = review.day_overview(self.conn, today)
        counts = {}
        for _, cat in items:
            counts[cat] = counts.get(cat, 0) + 1
        v.addWidget(QLabel(f"共 {len(items)} 堂　" + "　".join(f"{review.CATEGORY_LABELS[k]} {n}"
                                                             for k, n in counts.items())))
        for r, cat in items[:12]:
            v.addWidget(QLabel(f"{r['start_time']}　{r['student']}　{r['teacher']}　{r['room']}　"
                               f"<span style='color:#667'>{review.CATEGORY_LABELS[cat]}</span>"))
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
            v.addWidget(QLabel(f"{x['student']}　到期日 {x['valid_until'].isoformat()}　尚有 {x['unscheduled']} 堂未排"))
        v.addStretch()
        g.addWidget(c, row0 + 1, 1)

        # 延長申請
        c, v = card("延長時間申請（每次 7 天）")
        pe = leave.pending_extensions(self.conn)
        if not pe:
            v.addWidget(QLabel("沒有待核准的申請"))
        for x in pe:
            row = QHBoxLayout()
            row.addWidget(QLabel(f"{x['student']}　延長 {x['days']} 天　{x['reason']}　（{x['requested_by_name']} 申請）"))
            if s.can("extension_decide"):
                for text, ok in (("核准", True), ("駁回", False)):
                    b = QPushButton(text)
                    b.clicked.connect(lambda _=False, xid=x["id"], ok=ok: self.decide(xid, ok))
                    row.addWidget(b)
            v.addLayout(row)
        if pe and not s.can("extension_decide"):
            v.addWidget(QLabel("（需由管理員以上核准）"))
        v.addStretch()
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
        if st.license.state in (lic.MISSING, lic.INVALID, lic.WRONG_MACHINE):
            from ui.machine_code import MachineCodeRow
            v.addWidget(QLabel("本機機器碼（傳給開發者取得授權金鑰，再到「系統管理 → 授權」貼上）："))
            v.addWidget(MachineCodeRow(self))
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
        if st.overdue_days and s.can("unlock"):
            for d in st.overdue_days:
                row = QHBoxLayout()
                b = QPushButton(f"處理 {d} 逾期核對")
                b.setProperty("kind", "danger")
                b.clicked.connect(lambda _=False, d=d: self.open_review(clock.parse_date(d)))
                row.addWidget(b)
                e = QPushButton("這天公休／停電（豁免）")
                e.clicked.connect(lambda _=False, d=d: self.exempt(clock.parse_date(d)))
                row.addWidget(e)
                v.addLayout(row)
        v.addStretch()
        g.addWidget(c, row0 + 2, 1)

        # 交接事項
        c, v = card("交接事項（未完成）")
        notes = [n for n in handover.list_notes(self.conn, 0, now) if n["done_at"] is None]
        if not notes:
            v.addWidget(QLabel("沒有未完成的交接事項"))
        for n in notes[:5]:
            lab = QLabel(f"・{n['content'][:60]}{'…' if len(n['content']) > 60 else ''}"
                         f"　<span style='color:#667'>（{n['author']} {n['created_at'][5:16]}）</span>")
            lab.setWordWrap(True)
            v.addWidget(lab)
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
            v.addWidget(QLabel(f"{x['start_time']}–{rentals.end_time(x['start_time'], x['hours'])}　{x['room']}　"
                               f"{x['renter_name']}　<span style='color:#667'>{rentals.ATTENDED_LABELS[x['attended']]}</span>"))
        b = QPushButton("開啟租借清單")
        b.clicked.connect(self.open_rentals)
        v.addWidget(b)
        v.addStretch()
        g.addWidget(c, row0 + 3, 1)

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
        for i, (name, _) in enumerate(getattr(win, "pages", [])):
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

    def decide(self, xid, approve):
        pw = alerts.confirm_critical(self, "核准延長" if approve else "駁回延長",
                                     "確定" + ("核准" if approve else "駁回") + "這筆到期日延長申請？")
        if pw is not None and alerts.run(self, leave.decide_extension, self.conn, self.get_session(), xid, approve, pw,
                                         success="已處理")[0]:
            self.refresh()
