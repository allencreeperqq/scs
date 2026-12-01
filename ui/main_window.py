from datetime import datetime, timedelta

from PySide6.QtCore import QEvent, QObject, QTimer
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QListWidget, QMainWindow, QPushButton, QStackedWidget,
                               QVBoxLayout, QWidget)

from scs import auth, clock, guard
from scs.services import payments, review
from ui.admin_page import AdminPage
from ui.calendar_page import CalendarPage
from ui.crl_fetcher import RevocationFetcher
from ui.dashboard import Dashboard
from ui.login import LoginDialog
from ui.people_pages import StudentsPage, TeachersPage
from ui.reports_page import ReportsPage
from ui.review_dialog import ReviewDialog

IDLE_LOCK_MINUTES = 10
REVIEW_REMIND_MINUTES = 10


class ActivityFilter(QObject):
    def __init__(self):
        super().__init__()
        self.last = datetime.now()

    def eventFilter(self, obj, ev):
        if ev.type() in (QEvent.MouseButtonPress, QEvent.KeyPress, QEvent.Wheel):
            self.last = datetime.now()
        return False


class MainWindow(QMainWindow):
    def __init__(self, conn, session, activity):
        super().__init__()
        self.conn, self.session, self.activity = conn, session, activity
        self.review_open = False
        self.review_snoozed_until = None
        self.setWindowTitle("音樂教室點名系統")
        self.resize(1400, 860)

        root = QWidget()
        h = QHBoxLayout(root)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        side = QWidget()
        side.setObjectName("side")
        side.setStyleSheet("QWidget#side { background: #22303f; }")
        sv = QVBoxLayout(side)
        sv.setContentsMargins(0, 0, 0, 0)
        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        self.nav.setFixedWidth(170)
        sv.addWidget(self.nav)
        self.who = QLabel()
        self.who.setStyleSheet("color:#dfe6ee;padding:10px;")
        self.who.setWordWrap(True)
        sv.addWidget(self.who)
        out = QPushButton("登出")
        out.setStyleSheet("QPushButton { background: #33475b; color: #ffffff; border: none; padding: 10px; }"
                          "QPushButton:hover { background: #3b82c4; }")
        out.clicked.connect(self.logout)
        sv.addWidget(out)
        h.addWidget(side)

        right = QWidget()
        rv = QVBoxLayout(right)
        self.banner = QLabel()
        self.banner.setObjectName("banner")
        self.banner.setWordWrap(True)
        rv.addWidget(self.banner)
        self.stack = QStackedWidget()
        rv.addWidget(self.stack)
        h.addWidget(right, 1)
        self.setCentralWidget(root)

        self.build_pages()
        self.nav.currentRowChanged.connect(self.switch)
        self.nav.setCurrentRow(0)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(30_000)
        payments.log_expired_payments(conn)
        self.fetcher = RevocationFetcher(conn, self)
        self.fetcher.updated.connect(lambda changed, _msg: changed and self.switch(self.stack.currentIndex()))
        self.fetcher.start()
        self.update_status()

    def get_session(self):
        return self.session

    def build_pages(self):
        while self.stack.count():
            w = self.stack.widget(0)
            self.stack.removeWidget(w)
            w.deleteLater()
        self.nav.clear()
        gs = self.get_session
        self.pages = [("首頁", Dashboard(self.conn, gs)), ("日曆", CalendarPage(self.conn, gs)),
                      ("學生", StudentsPage(self.conn, gs)), ("老師", TeachersPage(self.conn, gs)),
                      ("報表", ReportsPage(self.conn, gs))]
        if self.session.is_admin:
            self.pages.append(("系統管理", AdminPage(self.conn, gs)))
        for name, page in self.pages:
            self.nav.addItem(name)
            self.stack.addWidget(page)
            if hasattr(page, "changed"):
                page.changed.connect(self.on_changed)
        self.who.setText(f"{self.session.display_name}\n（{'最高管理員' if self.session.is_admin else '職員'}）")

    def goto_admin_tab(self, tab_index):
        for i, (name, page) in enumerate(self.pages):
            if name == "系統管理":
                self.nav.setCurrentRow(i)
                page.tabs.setCurrentIndex(tab_index)

    def switch(self, i):
        if i < 0:
            return
        self.stack.setCurrentIndex(i)
        page = self.pages[i][1]
        for m in ("refresh", "reload", "reload_filters"):
            if hasattr(page, m):
                getattr(page, m)()
                break
        self.update_status()

    def on_changed(self):
        self.update_status()

    def update_status(self):
        st = guard.status(self.conn)
        reasons = st.reasons()
        warn = st.license.warning(clock.now().date())
        self.banner.setVisible(bool(reasons or warn))
        if reasons:
            prefix = "🔒 唯讀模式：" if st.read_only_for(self.session) else "⚠ "
            self.banner.setText(prefix + "　".join(reasons))
            self.banner.setStyleSheet("")
        elif warn:
            self.banner.setText("⚠ " + warn)
            self.banner.setStyleSheet("background:#d9822b;")

    # ----- 定時檢查 -----
    def tick(self):
        now = clock.now()
        if datetime.now() - self.activity.last > timedelta(minutes=IDLE_LOCK_MINUTES):
            self.lock()
            return
        self.update_status()
        payments.log_expired_payments(self.conn, now)
        snoozed = self.review_snoozed_until and now < self.review_snoozed_until
        if not self.review_open and not snoozed and review.is_review_due(self.conn, now):
            self.review_open = True
            d = ReviewDialog(self.conn, self.session, parent=self)
            d.showFullScreen()
            if d.exec() != ReviewDialog.Accepted:
                self.review_snoozed_until = now + timedelta(minutes=REVIEW_REMIND_MINUTES)
            self.review_open = False
            self.switch(self.stack.currentIndex())

    def lock(self):
        self.timer.stop()
        self.hide()
        d = LoginDialog(self.conn, "已鎖定", f"閒置超過 {IDLE_LOCK_MINUTES} 分鐘，請重新登入。")
        d.user.setText(self.session.username)
        d.pw.setFocus()
        if d.exec() != LoginDialog.Accepted:
            self.close()
            return
        changed_user = d.session.user_id != self.session.user_id
        self.session = d.session
        self.activity.last = datetime.now()
        if changed_user:
            self.build_pages()
            self.nav.setCurrentRow(0)
        self.show()
        self.timer.start(30_000)

    def logout(self):
        auth.logout(self.conn, self.session)
        self.activity.last = datetime.min
        self.tick()
