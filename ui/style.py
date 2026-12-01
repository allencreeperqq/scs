# Windows 11 用微軟正黑體；Linux 開發機用 Noto Sans CJK TC
FONT_STACK = "'Microsoft JhengHei UI', 'Microsoft JhengHei', 'Noto Sans CJK TC', 'Noto Sans TC', sans-serif"

# 主題色：light 淺色、dark 午夜模式
THEMES = {
    "light": {
        "text": "#1f2933", "window": "#f6f7f9", "base": "#ffffff", "alt": "#f0f3f7", "border": "#b8c2cc",
        "button": "#ffffff", "hover": "#eef4fb", "grid": "#dde3ea", "header": "#e8eef5", "header_border": "#d0d8e0",
        "muted": "#667788", "card": "#ffffff", "card_border": "#dde3ea", "disabled_text": "#a0a8b0",
        "disabled_bg": "#f0f0f0", "tooltip": "#ffffe8", "detail": "#ffffff", "placeholder": "#8a94a0",
        "selection": "#3b82c4",
    },
    "dark": {
        "text": "#e3e8ef", "window": "#12161c", "base": "#1b2129", "alt": "#20272f", "border": "#3a4553",
        "button": "#232b35", "hover": "#2c3744", "grid": "#2d3642", "header": "#232b35", "header_border": "#36414e",
        "muted": "#9aa7b5", "card": "#1b2129", "card_border": "#2d3642", "disabled_text": "#5c6672",
        "disabled_bg": "#1a1f26", "tooltip": "#2c3744", "detail": "#232b35", "placeholder": "#6f7b88",
        "selection": "#3b82c4",
    },
}

APP_QSS = """
* { font-family: FONT_STACK; font-size: FONT_SIZEpx; }
QWidget { color: {text}; }
QMainWindow, QDialog, QScrollArea, QScrollArea > QWidget > QWidget { background: {window}; }
QListWidget#nav { background: #22303f; color: #dfe6ee; border: none; font-size: NAV_SIZEpx; }
QListWidget#nav::item { padding: 12px 16px; }
QListWidget#nav::item:selected { background: #3b82c4; color: white; }
QPushButton { padding: 6px 14px; border-radius: 4px; border: 1px solid {border}; background: {button}; }
QPushButton:hover { background: {hover}; }
QPushButton[kind="primary"] { background: #2f6fb0; color: white; border-color: #2f6fb0; }
QPushButton[kind="danger"] { background: #c0392b; color: white; border-color: #c0392b; }
QPushButton:disabled { color: {disabled_text}; background: {disabled_bg}; }
QLineEdit, QComboBox, QDateEdit, QSpinBox, QPlainTextEdit { padding: 4px; border: 1px solid {border};
    border-radius: 4px; background: {base}; color: {text}; }
QComboBox QAbstractItemView { background: {base}; color: {text}; selection-background-color: {selection}; }
QTableWidget { background: {base}; alternate-background-color: {alt}; gridline-color: {grid}; color: {text}; }
QHeaderView::section { background: {header}; color: {text}; padding: 4px; border: none;
    border-right: 1px solid {header_border}; }
QTableCornerButton::section { background: {header}; border: none; }
QLabel#banner { background: #c0392b; color: white; padding: 8px; font-weight: bold; }
QLabel#h1 { font-size: H1_SIZEpx; font-weight: bold; }
QLabel#muted { color: {muted}; }
QLabel#detail { background: {detail}; border: 1px solid {card_border}; padding: 8px; }
QFrame#card { background: {card}; border: 1px solid {card_border}; border-radius: 6px; }
QGroupBox { border: 1px solid {card_border}; border-radius: 6px; margin-top: 14px; padding-top: 6px; }
QGroupBox::title { subcontrol-origin: margin; left: 8px; padding: 0 4px; }
QTabWidget::pane { background: {base}; border: 1px solid {card_border}; }
QTabBar::tab { background: {header}; color: {text}; padding: 6px 14px; }
QTabBar::tab:selected { background: {base}; }
QCalendarWidget QWidget { background: {base}; color: {text}; }
QToolTip { color: {text}; background: {tooltip}; border: 1px solid {border}; }
QProgressDialog, QMessageBox { background: {window}; }
"""


def build_qss(font_size=14, theme="light"):
    t = THEMES.get(theme, THEMES["light"])
    qss = (APP_QSS.replace("FONT_STACK", FONT_STACK).replace("FONT_SIZE", str(font_size))
           .replace("NAV_SIZE", str(font_size + 1)).replace("H1_SIZE", str(font_size + 6)))
    for k, v in t.items():
        qss = qss.replace("{" + k + "}", v)
    return qss


def build_palette(theme="light"):
    from PySide6.QtGui import QColor, QPalette
    t = THEMES.get(theme, THEMES["light"])
    p = QPalette()
    colors = {
        QPalette.Window: t["window"], QPalette.WindowText: t["text"], QPalette.Base: t["base"],
        QPalette.AlternateBase: t["alt"], QPalette.Text: t["text"], QPalette.Button: t["button"],
        QPalette.ButtonText: t["text"], QPalette.ToolTipBase: t["tooltip"], QPalette.ToolTipText: t["text"],
        QPalette.PlaceholderText: t["placeholder"], QPalette.Highlight: t["selection"],
        QPalette.HighlightedText: "#ffffff", QPalette.Link: "#5b9bd5" if theme == "dark" else "#2f6fb0",
        QPalette.BrightText: "#ffffff",
    }
    for role, c in colors.items():
        p.setColor(role, QColor(c))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, QColor(t["disabled_text"]))
    return p


def current_theme():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance()
    return app.property("scs_theme") or "light" if app else "light"


def apply_prefs(app, prefs):
    """套用設定頁的顯示設定（主題、字體大小、課堂顏色）。可在執行中重複呼叫。"""
    from PySide6.QtCore import Qt
    from scs.services.prefs import lesson_colors
    theme = prefs.get("theme", "light")
    app.setProperty("scs_theme", theme)
    try:
        app.styleHints().setColorScheme(Qt.ColorScheme.Dark if theme == "dark" else Qt.ColorScheme.Light)
    except AttributeError:  # 較舊的 Qt
        pass
    app.setPalette(build_palette(theme))
    LESSON_COLORS.update(lesson_colors(prefs))
    app.setStyleSheet(build_qss(prefs["font_size"], theme))


def apply_theme(app, prefs=None):
    """固定使用程式自己的主題（淺色或午夜模式），不跟隨系統深色模式（否則會出現白字配淺色底、看不到文字）。"""
    from PySide6.QtGui import QFont

    app.setStyle("Fusion")
    for fam in ("Microsoft JhengHei UI", "Microsoft JhengHei", "Noto Sans CJK TC"):
        f = QFont(fam, 10)
        if f.exactMatch() or fam == "Noto Sans CJK TC":
            app.setFont(f)
            break
    if prefs:
        apply_prefs(app, prefs)
    else:
        app.setPalette(build_palette("light"))
        app.setStyleSheet(build_qss())

# 課堂狀態色塊：(背景, 文字)
LESSON_COLORS = {
    "scheduled": ("#e3edf9", "#1d3f66"),
    "partial": ("#fff1c9", "#6b4e00"),
    "completed": ("#d6f2de", "#145a2a"),
    "leave": ("#ece6f7", "#4b3a73"),
    "absent": ("#fbdada", "#7a1a1a"),
    "cancelled": ("#eeeeee", "#888888"),
}
