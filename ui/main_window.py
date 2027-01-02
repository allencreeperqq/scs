import sqlite3
from datetime import datetime, timedelta

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel, QListWidget, QMainWindow, QPushButton,
                               QScrollArea, QStackedWidget, QVBoxLayout, QWidget)
from shiboken6 import isValid

from scs import auth, clock, guard
from scs.services import payments, prefs as prefs_svc, review
from ui import alerts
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
ADMIN_TAB_PERMS = ("user_manage", "staff_password_reset", "room_manage", "license_import", "audit_view",
                   "backup_restore")


class LazyPages:
    """左側選單的各頁：第一次點進去才建立（v1.1.4，原本啟動時全部建好，3 年資料光學生頁就要 4.9 秒）。

    用起來像 [(名稱, 頁面), ...]：取用某一頁（索引、迭代）時才建立那一頁。
    只需要名稱時用 names，不會建立任何頁面。
    """

    def __init__(self, stack, entries, on_built):
        self.stack, self.entries, self.on_built = stack, entries, on_built     # entries: [(名稱, 建立函式)]
        self.built = {}
        self.names = [n for n, _ in entries]
        for _ in entries:
            stack.addWidget(QWidget())                                         # 先放空白頁占位

    def page(self, i):
        if i not in self.built:
            w = self.entries[i][1]()
            # 每頁外面包一層捲動區：頁面內容比視窗高（例如報表頁約 900 像素）時出現捲軸，
            # 而不是把整個視窗撐得比螢幕還高（1366×768 小筆電、125%／150% 縮放時按鈕會跑到螢幕外）
            wrap = QScrollArea()
            wrap.setObjectName("pageScroll")
            wrap.setWidgetResizable(True)
            wrap.setFrameShape(QFrame.NoFrame)
            wrap.setWidget(w)
            old = self.stack.widget(i)
            current = self.stack.currentIndex()
            self.stack.removeWidget(old)
            old.deleteLater()
            self.stack.insertWidget(i, wrap)
            if current == i:
                self.stack.setCurrentIndex(i)
            self.built[i] = w
            self.on_built(w)
        return self.built[i]

    def built_page(self, i):
        return self.built.get(i)

    def __len__(self):
        return len(self.entries)

    def __getitem__(self, i):
        i = range(len(self))[i]
        return self.names[i], self.page(i)

    def __iter__(self):
        return (self[i] for i in range(len(self)))

    def __bool__(self):
        return bool(self.entries)


class ActivityFilter(QObject):
    def __init__(self):
        super().__init__()
        self.last = datetime.now()

    def watch(self, window):
        """監看這個視窗（QWindow）的滑鼠與鍵盤。同一個視窗重複掛上只算一次。"""
        if window is not None:
            window.installEventFilter(self)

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
        from ui import glass
        self.translucent = glass.supported()       # 必須在視窗建立前設定透明背景（側邊欄毛玻璃）
        self.glass_ok = False                      # 第一次顯示後才知道背景模糊有沒有開成功
        if self.translucent:
            self.setAttribute(Qt.WA_TranslucentBackground)
        self.refresh_title()
        self.resize(1400, 860)

        root = QWidget()
        h = QHBoxLayout(root)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        side = QWidget()
        side.setObjectName("side")
        side.setAttribute(Qt.WA_StyledBackground, True)
        self.side = side
        sv = QVBoxLayout(side)
        sv.setContentsMargins(0, 0, 0, 0)
        sv.setSpacing(0)
        self.prefs = prefs_svc.get_prefs(conn)
        import scs
        from scs import license as lic
        brand = QLabel(scs.APP_SHORT)
        brand.setObjectName("brand")
        sv.addWidget(brand)
        self.brand_sub = QLabel(lic.store_name(conn) or "Music center")
        self.brand_sub.setObjectName("brandSub")
        self.brand_sub.setWordWrap(True)
        sv.addWidget(self.brand_sub)
        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        self.nav.setFixedWidth(self.prefs["nav_width"])
        sv.addWidget(self.nav)
        self.progress = QLabel()
        self.progress.setObjectName("progress")
        self.progress.setWordWrap(True)
        self.progress.setVisible(False)
        sv.addWidget(self.progress)
        self.who = QLabel()
        self.who.setObjectName("who")
        self.who.setWordWrap(True)
        sv.addWidget(self.who)
        me = QPushButton("我的帳號")
        me.setObjectName("account")
        me.setToolTip("修改自己的顯示名稱、密碼")
        me.clicked.connect(self.edit_account)
        sv.addWidget(me)
        shift = QPushButton("⇄  交班（換人登入）")
        shift.setObjectName("shift")
        shift.setToolTip("不用關掉程式：下一位同事直接輸入自己的帳號密碼接手")
        shift.clicked.connect(self.shift_change)
        sv.addWidget(shift)
        out = QPushButton("登出")
        out.setObjectName("logout")
        out.clicked.connect(self.logout)
        sv.addWidget(out)
        h.addWidget(side)

        right = QWidget()
        right.setObjectName("mainArea")                 # 右邊工作區自己畫不透明的漸層，只有側邊欄透明
        right.setAttribute(Qt.WA_StyledBackground, True)
        rv = QVBoxLayout(right)
        rv.setContentsMargins(18, 14, 18, 14)
        rv.setSpacing(10)
        self.banner = QLabel()
        self.banner.setObjectName("banner")
        self.banner.setWordWrap(True)
        rv.addWidget(self.banner)
        self.stack = QStackedWidget()
        rv.addWidget(self.stack)
        h.addWidget(right, 1)
        self.setCentralWidget(root)

        self.apply_side_style()
        self.build_pages()
        self.nav.currentRowChanged.connect(self.switch)
        self.nav.setCurrentRow(0)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(30_000)
        payments.log_expired_payments(conn)
        self.expired_checked_on = clock.now().date()
        self.history_busy = False
        from scs.services import report_lock
        report_lock.migrate_storage(conn)              # 舊的固定遮罩 → DPAPI（審查 S1、S2）
        self.security_warnings = self.security_check()
        self.backup_thread = None
        self.backup_poll = QTimer(self)
        self.backup_poll.setInterval(200)
        self.backup_poll.timeout.connect(self.finish_backup)
        QTimer.singleShot(500, self, self.daily_backup)  # 視窗先出現再備份
        QTimer.singleShot(1500, self.export_history)    # 視窗先出現，總表 PDF 之後一個月一個月慢慢做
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
        if hasattr(self, "brand_sub"):
            self.brand_sub.setText(name or "Music center")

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
        self.finish_backup(wait=True)            # 備份還沒做完就關程式：等它做完，不留下半份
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
        conn, gs = self.conn, self.get_session
        entries = [("首頁", lambda: Dashboard(conn, gs)), ("日曆", lambda: CalendarPage(conn, gs)),
                   ("交接事項", lambda: HandoverPage(conn, gs)),
                   ("學生", lambda: StudentsPage(conn, gs)), ("老師", lambda: TeachersPage(conn, gs)),
                   ("報表", lambda: ReportsPage(conn, gs)), ("設定", lambda: SettingsPage(conn, gs))]
        if any(self.session.can(p) for p in ADMIN_TAB_PERMS):
            entries.append(("系統管理", lambda: AdminPage(conn, gs)))
        self.pages = LazyPages(self.stack, entries, self._page_built)
        for name in self.pages.names:
            self.nav.addItem(name)
        self.show_who()

    def show_who(self):
        self.who.setText(f"{self.session.display_name}\n（{self.session.role_label}）")

    def edit_account(self):
        """我的帳號（v1.1.10）：自己改顯示名稱、密碼。"""
        from ui.account_dialog import AccountDialog
        d = AccountDialog(self.conn, self.session, self)
        d.exec()
        if d.session != self.session and d.session.user_id == self.session.user_id:
            self.session = d.session
            self.show_who()
            self.switch(self.stack.currentIndex())       # 目前頁面上的名字也換掉

    def _page_built(self, page):
        if hasattr(page, "changed"):
            page.changed.connect(self.on_changed)

    def page_names(self):
        return list(self.pages.names)

    def goto_admin_tab(self, tab):
        """tab：分頁名稱（例如「教室與時段」）。"""
        for i, name in enumerate(self.pages.names):
            if name == "系統管理":
                self.nav.setCurrentRow(i)
                self.pages.page(i).select_tab(tab)

    def showEvent(self, ev):
        from ui.util import fit_window
        fit_window(self)                          # 視窗比螢幕大（小筆電、螢幕縮放）時縮到螢幕裡
        super().showEvent(ev)
        if self.translucent and not self.glass_ok:
            from ui import glass
            self.glass_ok = glass.enable(self, self.prefs["theme"] == "dark")
            self.setProperty("glass", self.glass_ok)
            self.style().unpolish(self)
            self.style().polish(self)
            self.apply_side_style()

    def apply_side_style(self, transparency=None):
        """左側選單的透明度（設定頁拖動滑桿時即時預覽，transparency 是預覽值）。"""
        from ui import glass
        from ui.style import side_qss
        t = self.prefs["side_transparency"] if transparency is None else transparency
        allowed = self.glass_ok or not self.translucent       # 透明背景設了、模糊卻沒開成功：一律不透明
        self.side.setStyleSheet(side_qss(self.prefs["theme"], glass.side_alpha(t, allowed)))

    def apply_settings(self):
        """設定頁儲存後：重新套用字體、顏色、選單寬度並重建各頁。"""
        self.prefs = prefs_svc.get_prefs(self.conn)
        apply_prefs(QApplication.instance(), self.prefs)
        self.apply_side_style()
        if self.glass_ok:
            from ui import glass
            glass.set_dark_titlebar(self, self.prefs["theme"] == "dark")
        self.nav.setFixedWidth(self.prefs["nav_width"])
        current = self.nav.currentRow()
        self.build_pages()
        self.nav.setCurrentRow(max(0, min(current, self.nav.count() - 1)))

    def switch(self, i):
        if i < 0:
            return
        fresh = i not in self.pages.built
        page = self.pages.page(i)
        self.stack.setCurrentIndex(i)
        if not fresh:                         # 剛建立的頁面已經是最新的，不用再查一次
            for m in ("refresh", "reload", "reload_filters"):
                if hasattr(page, m):
                    getattr(page, m)()
                    break
        self.update_status()

    def on_changed(self):
        self.update_status()

    def update_badges(self, st=None):
        """左側選單「交接事項」顯示未完成件數。st：已經算好的 guard.status（一次 tick 只算一次）。"""
        from scs.services import handover
        import scs
        from scs import update_feed, updater
        n = handover.open_count(self.conn)
        lic_ok = (st or guard.status(self.conn)).license.ok
        new = update_feed.status(self.conn, scs.__version__, updater.runtime_version(), lic_ok)["state"]
        for i, name in enumerate(self.pages.names):
            if name == "交接事項" and i < self.nav.count():
                self.nav.item(i).setText(f"交接事項（{n}）" if n else "交接事項")
            if name == "設定" and i < self.nav.count():
                self.nav.item(i).setText("設定（有新版本）" if new in ("available", "installer") else "設定")

    def on_update_checked(self, _ok, _msg):
        self.update_badges()
        page = self.pages.built_page(self.stack.currentIndex()) if self.pages else None
        if isinstance(page, SettingsPage):
            page.refresh()

    def update_status(self):
        try:
            st = guard.status(self.conn)
        except sqlite3.ProgrammingError:          # 資料庫已關閉（程式結束中），計時器晚到一步
            return
        self.update_badges(st)
        reasons = st.reasons()
        warns = getattr(self, "security_warnings", [])
        self.banner.setVisible(bool(reasons or warns))
        if warns:
            self.banner.setText("⚠ 安全警示：" + "　".join(warns) + ("　｜　" + "　".join(reasons) if reasons else ""))
            self.banner.setStyleSheet("")          # 紅色（樣式表的 #banner）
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
        anchor.save(self.conn)                          # 稽核錨點（內容沒變就不寫）
        if self.expired_checked_on != now.date():       # 到期作廢一天算一次就夠（換日時）
            payments.log_expired_payments(self.conn, now)
            self.expired_checked_on = now.date()
        self.daily_backup(now)
        self.export_history(now)
        snoozed = self.review_snoozed_until and now < self.review_snoozed_until
        if (self.prefs["review_popup"] and not self.review_open and not snoozed
                and review.is_review_due(self.conn, now)):
            if not self.open_review(auto=True):
                self.review_snoozed_until = now + timedelta(minutes=REVIEW_REMIND_MINUTES)

    def daily_backup(self, now=None):
        """每天自動備份資料庫；失敗只提醒，不影響使用。

        v1.1.9：複製與檢查檔案在背景執行緒做（用自己的唯讀連線），開程式不用等；結果由主執行緒寫回。
        """
        import threading
        from scs import backup
        try:
            if self.backup_thread is not None or not backup.daily_due(self.conn, now):
                return
            path, keep, extra = backup.db_path(self.conn), self.prefs["backup_keep"], self.prefs["backup_extra_dir"]
        except Exception as e:  # noqa: BLE001
            self.show_banner(f"⚠ 自動備份失敗：{e}")
            return
        now = now or clock.now()
        result = {}

        def work():
            from ui.report_job import open_readonly
            try:
                src = open_readonly(path)
                try:
                    result["ok"] = backup.make_daily(src, keep, extra, now)
                finally:
                    src.close()
            except Exception as e:  # noqa: BLE001 — 失敗原因帶回主執行緒顯示
                result["error"] = e
        self.backup_result, self.backup_now = result, now
        self.backup_thread = threading.Thread(target=work, name="daily-backup")
        self.backup_thread.start()
        self.backup_poll.start()

    def finish_backup(self, wait=False):
        """背景備份做完了：寫回狀態並顯示警告。wait=True（關閉程式時）會等它做完。"""
        from scs import backup
        t = self.backup_thread
        if t is None or (t.is_alive() and not wait):
            return
        t.join()
        self.backup_poll.stop()
        self.backup_thread = None
        try:
            if "error" in self.backup_result:
                raise self.backup_result["error"]
            _, extra_err = backup.finish_daily(self.conn, *self.backup_result["ok"], self.backup_now)
            if extra_err:
                self.show_banner("⚠ " + extra_err)
        except Exception as e:  # noqa: BLE001
            self.show_banner(f"⚠ 自動備份失敗：{e}")

    def show_banner(self, text):
        self.banner.setVisible(True)
        self.banner.setText(text)

    def export_history(self, now=None):
        """每月自動匯出總表到 history 資料夾；失敗只記錄，不影響使用。

        視窗出現後才開始，一次只做一個月，左下角顯示進度。v1.1.9：在另一個程序產生，畫面不會停住。
        """
        from ui import history
        if self.history_busy:
            return
        try:
            due = history.months_due(self.conn, (now or clock.now()).date())
            if not due or not history.can_export(self.conn):
                return
            y, m = due[0]
            self.history_busy = True
            self.set_progress(f"正在產生 {y} 年 {m} 月總表…（剩 {len(due)} 個月）")

            def done(error):
                if not isValid(self):                           # 程式正在結束
                    return
                if error:
                    self.history_failed(error, error)
                    return
                self.history_busy = False
                self.set_progress("")
                if len(due) > 1:
                    QTimer.singleShot(300, self, lambda: self.export_history(now))
            history.start_one(self.conn, y, m, done, now)
        except sqlite3.ProgrammingError:                        # 資料庫已關閉（程式正在結束）
            self.history_busy = False
        except Exception as e:      # noqa: BLE001 — 匯出失敗不能讓程式停住
            import traceback
            self.history_failed(e, traceback.format_exc())

    def history_failed(self, error, detail):
        from ui import history
        self.history_busy = False
        self.set_progress("")
        try:
            path = history.db_path(self.conn)
            if path:
                from scs import errlog
                errlog.write(path.parent / "error.log", "自動匯出總表失敗", detail)
        except Exception:       # noqa: BLE001
            pass
        self.show_banner(f"⚠ 自動匯出上個月總表失敗：{error}（詳見 error.log）")

    def set_progress(self, text):
        self.progress.setText(text)
        self.progress.setVisible(bool(text))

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
        if changed_user:
            self.show_my_notes()

    def shift_change(self):
        """交班（v1.1.5）：程式不用關，下一位同事直接登入接手。取消就繼續用目前的帳號。"""
        from scs import audit
        from scs.services import handover
        from ui.agreement_dialog import ensure_accepted
        from ui.rescue_dialog import ensure_rescue_code
        n = handover.open_count(self.conn)
        hint = (f"目前登入：{self.session.display_name}。請下一位同事輸入自己的帳號密碼；"
                "按「取消」或關閉這個視窗，會繼續使用目前的帳號。"
                + (f"\n目前有 {n} 件未完成的交接事項。" if n else ""))
        d = LoginDialog(self.conn, "交班", hint, parent=self)
        d.setWindowModality(Qt.WindowModal)
        d.user.setFocus()
        if d.exec() != LoginDialog.Accepted or d.session is None:
            return False
        old, new = self.session, d.session
        if new.user_id == old.user_id:
            return False
        if not ensure_accepted(self.conn, new.user_id):      # 最高管理員還沒同意新版契約：維持原本的帳號
            auth.logout(self.conn, new)
            return False
        ensure_rescue_code(self.conn, new.user_id, self)
        auth.logout(self.conn, old)
        from scs.db import transaction
        with transaction(self.conn):
            audit.log(self.conn, new.user_id, "auth.shift", "user", new.user_id,
                      before={"user_id": old.user_id}, after={"user_id": new.user_id},
                      summary=f"交班：{old.display_name} → {new.display_name}")
        self.session = new
        self.activity.last = datetime.now()
        self.build_pages()
        self.nav.setCurrentRow(0)
        self.update_status()
        alerts.info(self, f"已交班，現在是 {new.display_name}")
        self.show_my_notes()
        return True

    def show_my_notes(self):
        """換人登入後：有指定給這個人的未完成事項，就提醒並打開交接頁（只看指定給我的）。"""
        from scs.services import handover
        mine = handover.open_count(self.conn, self.session.user_id)
        if not mine:
            return
        names = self.page_names()
        if "交接事項" not in names:
            return
        i = names.index("交接事項")
        self.nav.setCurrentRow(i)
        page = self.pages.built_page(i)
        if page is not None and hasattr(page, "mine_box"):
            page.mine_box.setChecked(True)
        alerts.info(self, f"有 {mine} 件交接／待辦事項指定由你處理（已打開交接事項）")

    def logout(self):
        auth.logout(self.conn, self.session)
        self.lock("已登出。請登入。", "登入")
