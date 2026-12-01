# Windows 11 用微軟正黑體；Linux 開發機用 Noto Sans CJK TC
FONT_STACK = "'Microsoft JhengHei UI', 'Microsoft JhengHei', 'Noto Sans CJK TC', 'Noto Sans TC', sans-serif"

APP_QSS = """
* { font-family: FONT_STACK_PLACEHOLDER; font-size: FONT_SIZE_PLACEHOLDERpx; }
QWidget { color: #1f2933; }
QMainWindow, QDialog { background: #f6f7f9; }
QListWidget#nav { background: #22303f; color: #dfe6ee; border: none; font-size: NAV_SIZE_PLACEHOLDERpx; }
QListWidget#nav::item { padding: 12px 16px; }
QListWidget#nav::item:selected { background: #3b82c4; color: white; }
QPushButton { padding: 6px 14px; border-radius: 4px; border: 1px solid #b8c2cc; background: white; }
QPushButton:hover { background: #eef4fb; }
QPushButton[kind="primary"] { background: #2f6fb0; color: white; border-color: #2f6fb0; }
QPushButton[kind="danger"] { background: #c0392b; color: white; border-color: #c0392b; }
QPushButton:disabled { color: #aaa; background: #f0f0f0; }
QLineEdit, QComboBox, QDateEdit, QSpinBox, QPlainTextEdit { padding: 4px; border: 1px solid #b8c2cc;
    border-radius: 4px; background: white; }
QTableWidget { background: white; gridline-color: #dde3ea; }
QHeaderView::section { background: #e8eef5; padding: 4px; border: none; border-right: 1px solid #d0d8e0; }
QLabel#banner { background: #c0392b; color: white; padding: 8px; font-weight: bold; }
QLabel#h1 { font-size: H1_SIZE_PLACEHOLDERpx; font-weight: bold; }
QLabel#muted { color: #667; }
QFrame#card { background: white; border: 1px solid #dde3ea; border-radius: 6px; }
QTabWidget::pane { background: white; }
QToolTip { color: #1f2933; background: #ffffe8; border: 1px solid #ccc; }
""".replace("FONT_STACK_PLACEHOLDER", FONT_STACK)


def build_qss(font_size=14):
    return (APP_QSS.replace("FONT_SIZE_PLACEHOLDER", str(font_size))
            .replace("NAV_SIZE_PLACEHOLDER", str(font_size + 1))
            .replace("H1_SIZE_PLACEHOLDER", str(font_size + 6)))


def apply_prefs(app, prefs):
    """套用設定頁的顯示設定（字體大小、課堂顏色）。可在執行中重複呼叫。"""
    from scs.services.prefs import lesson_colors
    LESSON_COLORS.update(lesson_colors(prefs))
    app.setStyleSheet(build_qss(prefs["font_size"]))


def apply_theme(app, prefs=None):
    """固定使用淺色主題，不跟隨系統深色模式（否則會出現白字配淺色底、看不到文字）。"""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QFont, QPalette

    app.setStyle("Fusion")
    try:
        app.styleHints().setColorScheme(Qt.ColorScheme.Light)
    except AttributeError:  # 較舊的 Qt
        pass
    p = QPalette()
    colors = {
        QPalette.Window: "#f6f7f9", QPalette.WindowText: "#1f2933", QPalette.Base: "#ffffff",
        QPalette.AlternateBase: "#f0f3f7", QPalette.Text: "#1f2933", QPalette.Button: "#ffffff",
        QPalette.ButtonText: "#1f2933", QPalette.ToolTipBase: "#ffffe8", QPalette.ToolTipText: "#1f2933",
        QPalette.PlaceholderText: "#8a94a0", QPalette.Highlight: "#3b82c4", QPalette.HighlightedText: "#ffffff",
        QPalette.Link: "#2f6fb0", QPalette.BrightText: "#ffffff",
    }
    for role, c in colors.items():
        p.setColor(role, QColor(c))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, QColor("#a0a8b0"))
    app.setPalette(p)
    for fam in ("Microsoft JhengHei UI", "Microsoft JhengHei", "Noto Sans CJK TC"):
        f = QFont(fam, 10)
        if f.exactMatch() or fam == "Noto Sans CJK TC":
            app.setFont(f)
            break
    if prefs:
        apply_prefs(app, prefs)
    else:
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
