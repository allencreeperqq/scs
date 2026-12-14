from datetime import datetime, timedelta

from PySide6.QtCore import QEvent, QObject, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QListWidget, QMainWindow, QPushButton,
                               QStackedWidget, QVBoxLayout, QWidget)

from scs import auth, clock, guard
from scs.services import payments, prefs as prefs_svc, review
from ui.admin_page import AdminPage
from ui.calendar_page import CalendarPage
from ui.crl_fetcher import RevocationFetcher
from ui.dashboard import Dashboard
from ui.login import LoginDialog
from ui.people_pages import StudentsPage, TeachersPage
from ui.reports_page import ReportsPage
from ui.handover_page import HandoverPage
from ui.review_dialog import ReviewDialog
from ui.settings_page import SettingsPage
from ui.style import apply_prefs

REVIEW_REMIND_MINUTES = 10
ADMIN_TAB_PERMS = ("user_manage", "room_manage", "license_import", "audit_view", "backup_restore")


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
        self.ended_notified = False
        self.title_suffix = ""
        self.refresh_title()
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
        self.prefs = prefs_svc.get_prefs(conn)
        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        self.nav.setFixedWidth(self.prefs["nav_width"])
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
        from scs.services import report_lock
        report_lock.migrate_storage(conn)              # 舊的固定遮罩 → DPAPI（審查 S1、S2）
        self.security_warnings = self.security_check()
        self.daily_backup()
        self.export_history()
        self.fetcher = RevocationFetcher(conn, self)
        self.fetcher.updated.connect(self.on_license_fetched)
        self.fetcher.start()
        from ui.update_checker import UpdateChecker
        self.updates = UpdateChecker(conn, self)
        self.updates.checked.connect(self.on_update_checked)
        self.updates.start()
        self.update_status()

    def get_session(self):
        return self.session

    def refresh_title(self):
        """視窗標題：門市名稱｜Student system of Music center（SSMC） v版本。"""
        import scs
        from scs import license as lic
        name = lic.store_name(self.conn)
        self.setWindowTitle((f"{name}｜" if name else "") + f"{scs.APP_NAME}（{scs.APP_SHORT}）  v{scs.__version__}"
                            + self.title_suffix)

    def on_license_fetched(self, changed, msg):
        if not changed:
            return
        self.switch(self.stack.currentIndex())

    def security_check(self):
        """開程式時：稽核紀錄是否被截尾或刪改、程式碼是否被換回舊版（審查 S5、S6）。回傳警示文字。"""
        import scs
        from scs import anchor, updater
        out = []
        try:
            out += anchor.startup_check(self.conn)
            msg = anchor.check_version(scs.__version__, updater.code_source())
            if msg:
                from scs.db import transaction
                from scs import audit
                with transaction(self.conn):
                    audit.log(self.conn, None, "app.version_downgrade", after={"version": scs.__version__},
                              summary="⚠ " + msg)
                out.append(msg)
        except Exception as e:          # noqa: BLE001 —— 檢查本身出錯不能讓程式開不起來
            out.append(f"安全檢查無法完成：{e}")
        return out

    def closeEvent(self, ev):
        from scs import anchor
        try:
            anchor.save(self.conn)
        except Exception:               # noqa: BLE001
            pass
        super().closeEvent(ev)

    def build_pages(self):
        while self.stack.count():
            w = self.stack.widget(0)
            self.stack.removeWidget(w)
            w.deleteLater()
        self.nav.clear()
        gs = self.get_session
        self.pages = [("首頁", Dashboard(self.conn, gs)), ("日曆", CalendarPage(self.conn, gs)),
                      ("交接事項", HandoverPage(self.conn, gs)),
                      ("學生", StudentsPage(self.conn, gs)), ("老師", TeachersPage(self.conn, gs)),
                      ("報表", ReportsPage(self.conn, gs)), ("設定", SettingsPage(self.conn, gs))]
        if any(self.session.can(p) for p in ADMIN_TAB_PERMS):
            self.pages.append(("系統管理", AdminPage(self.conn, gs)))
        for name, page in self.pages:
            self.nav.addItem(name)
            self.stack.addWidget(page)
            if hasattr(page, "changed"):
                page.changed.connect(self.on_changed)
        self.who.setText(f"{self.session.display_name}\n（{self.session.role_label}）")

    def goto_admin_tab(self, tab):
        """tab：分頁名稱（例如「教室與時段」）。"""
        for i, (name, page) in enumerate(self.pages):
            if name == "系統管理":
                self.nav.setCurrentRow(i)
                page.select_tab(tab)

    def apply_settings(self):
        """設定頁儲存後：重新套用字體、顏色、選單寬度並重建各頁。"""
        self.prefs = prefs_svc.get_prefs(self.conn)
        apply_prefs(QApplication.instance(), self.prefs)
        self.nav.setFixedWidth(self.prefs["nav_width"])
        current = self.nav.currentRow()
        self.build_pages()
        self.nav.setCurrentRow(max(0, min(current, self.nav.count() - 1)))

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

    def update_badges(self):
        """左側選單「交接事項」顯示未完成件數。"""
        from scs.services import handover
        import scs
        from scs import update_feed, updater
        n = handover.open_count(self.conn)
        st = guard.status(self.conn).license
        new = update_feed.status(self.conn, scs.__version__, updater.runtime_version(), st.ok)["state"]
        for i, (name, _) in enumerate(self.pages):
            if name == "交接事項" and i < self.nav.count():
                self.nav.item(i).setText(f"交接事項（{n}）" if n else "交接事項")
            if name == "設定" and i < self.nav.count():
                self.nav.item(i).setText("設定（有新版本）" if new in ("available", "installer") else "設定")

    def on_update_checked(self, _ok, _msg):
        self.update_badges()
        page = self.pages[self.stack.currentIndex()][1] if self.pages else None
        if isinstance(page, SettingsPage):
            page.refresh()

    def update_status(self):
        self.update_badges()
        st = guard.status(self.conn)
        reasons = st.reasons()
        warns = getattr(self, "security_warnings", [])
        self.banner.setVisible(bool(reasons or warns))
        if warns:
            self.banner.setText("⚠ 安全警示：" + "　".join(warns) + ("　｜　" + "　".join(reasons) if reasons else ""))
            self.banner.setStyleSheet("background:#c0392b;color:white;font-weight:bold;")
        elif reasons:
            prefix = "🔒 唯讀模式：" if st.read_only_for(self.session) else "⚠ "
            self.banner.setText(prefix + "　".join(reasons))
            self.banner.setStyleSheet("")
        if st.license.ended and not self.ended_notified:
            self.ended_notified = True
            QTimer.singleShot(0, self.notify_ended)

    def notify_ended(self):
        """開發者已經停止更新維護該系統（撤銷或到期）：每次開啟程式提醒一次，按確定後照常使用全部功能。"""
        from scs import license as lic
        from ui import alerts
        alerts.notice(self, lic.ENDED_NOTICE, lic.ENDED_MESSAGE + "。",
                      "按「確定」後可以繼續使用全部功能與全部資料，只是不再提供程式更新與維護。", red=True)

    # ----- 定時檢查 -----
    def tick(self):
        now = clock.now()
        idle = self.prefs["idle_logout_minutes"]          # 0 = 不自動登出（預設）
        if idle and datetime.now() - self.activity.last > timedelta(minutes=idle):
            self.lock(f"閒置超過 {idle} 分鐘，請重新登入。")
            return
        self.update_status()
        from scs import anchor
        anchor.save(self.conn)                          # 每 30 秒記下稽核錨點（只記已寫入的紀錄）
        payments.log_expired_payments(self.conn, now)
        self.daily_backup(now)
        self.export_history(now)
        snoozed = self.review_snoozed_until and now < self.review_snoozed_until
        if (self.prefs["review_popup"] and not self.review_open and not snoozed
                and review.is_review_due(self.conn, now)):
            if not self.open_review(auto=True):
                self.review_snoozed_until = now + timedelta(minutes=REVIEW_REMIND_MINUTES)

    def daily_backup(self, now=None):
        """每天自動備份資料庫；失敗只提醒，不影響使用。"""
        from scs import backup
        try:
            if backup.daily_due(self.conn, now):
                _, extra_err = backup.run_daily(self.conn, self.prefs["backup_keep"], self.prefs["backup_extra_dir"], now)
                if extra_err:
                    self.banner.setVisible(True)
                    self.banner.setText("⚠ " + extra_err)
        except Exception as e:  # noqa: BLE001
            self.banner.setVisible(True)
            self.banner.setText(f"⚠ 自動備份失敗：{e}")

    def export_history(self, now=None):
        """每月自動匯出總表到 history 資料夾；失敗只記錄，不影響使用。"""
        from ui import history
        try:
            if history.months_due(self.conn, (now or clock.now()).date()):
                history.export_due(self.conn, now)
        except Exception as e:      # noqa: BLE001 — 匯出失敗不能讓程式停住
            import traceback
            path = history.db_path(self.conn)
            if path:
                from scs import errlog
                errlog.write(path.parent / "error.log", "自動匯出總表失敗", traceback.format_exc())
            self.banner.setVisible(True)
            self.banner.setText(f"⚠ 自動匯出上個月總表失敗：{e}（詳見 error.log）")

    def open_review(self, day=None, auto=False):
        """開啟核對視窗。整個程式同一時間只會有一個核對視窗（自動跳出與手動開啟共用這裡）。

        回傳是否完成簽核。
        """
        if self.review_open:
            return False
        self.review_open = True
        try:
            if self.isMinimized() or not self.isVisible():
                self.showNormal()
            self.raise_()
            self.activateWindow()
            d = ReviewDialog(self.conn, self.session, day or None, parent=self)
            # 一般的大視窗（不用全螢幕）：全螢幕時，從核對視窗再開的簽到／確認視窗會被壓在後面而無法點擊
            screen = (self.screen() or QGuiApplication.primaryScreen()).availableGeometry()
            d.resize(int(screen.width() * 0.8), int(screen.height() * 0.8))
            d.move(screen.center() - d.rect().center())
            ok = d.exec() == ReviewDialog.Accepted
        finally:
            self.review_open = False
        self.switch(self.stack.currentIndex())
        return ok

    def lock(self, message="請重新登入。", title="已鎖定"):
        self.timer.stop()
        self.hide()
        d = LoginDialog(self.conn, title, message)
        d.user.setText(self.session.username)
        d.pw.setFocus()
        if d.exec() != LoginDialog.Accepted:
            self.close()
            return
        from ui.agreement_dialog import ensure_accepted
        if not ensure_accepted(self.conn, d.session.user_id):
            self.close()
            return
        from ui.rescue_dialog import ensure_rescue_code
        ensure_rescue_code(self.conn, d.session.user_id, self)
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
        self.lock("已登出。請登入。", "登入")
