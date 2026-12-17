# Windows 11 用微軟正黑體；Linux 開發機用 Noto Sans CJK TC
FONT_STACK = "'Microsoft JhengHei UI', 'Microsoft JhengHei', 'Noto Sans CJK TC', 'Noto Sans TC', sans-serif"

# 主題色：light 淺色、dark 午夜模式
# v1.1.4：毛玻璃（類似 Apple 的半透明卡片）介面：「漸層背景＋半透明卡片＋白色細框＋大圓角」。
# v1.1.5：左側選單在 Windows 上真的透出後面的桌面並模糊（ui/glass.py），透明度可在設定調整；
# 淺色主題的側邊欄改成淺色毛玻璃（深色字），像 macOS 的側邊欄。
THEMES = {
    "light": {
        "text": "#1d1d1f", "window": "#f2f4f8", "base": "rgba(255,255,255,0.86)", "alt": "rgba(240,244,250,0.86)",
        "border": "rgba(60,70,90,0.18)", "button": "rgba(255,255,255,0.78)", "hover": "rgba(255,255,255,0.98)",
        "grid": "rgba(60,70,90,0.10)", "header": "rgba(246,248,252,0.92)", "header_border": "rgba(60,70,90,0.10)",
        "muted": "#6e6e73", "card": "rgba(255,255,255,0.66)", "card_border": "rgba(255,255,255,0.95)",
        "disabled_text": "#a1a1a6", "disabled_bg": "rgba(235,237,241,0.7)", "tooltip": "#fbfbfd",
        "detail": "rgba(255,255,255,0.78)", "placeholder": "#8e8e93", "selection": "#0a84ff",
        "bg_top": "#e8eef8", "bg_mid": "#f3f0fa", "bg_bottom": "#eef6f4",
        "side": "rgba(246,247,250,0.92)", "side_rgb": "246,247,250", "side_text": "#1d1d1f",
        "side_muted": "#6e6e73", "side_hover": "rgba(0,0,0,0.06)", "side_button": "rgba(0,0,0,0.06)",
        "side_line": "rgba(0,0,0,0.08)", "progress": "#b35c00",
        "accent": "#0a84ff", "accent_hover": "#0071e3", "danger": "#ff3b30", "shadow": "rgba(31,45,70,0.10)",
        "dialog": "#f6f7fb", "solid": "#ffffff",
    },
    "dark": {
        "text": "#f2f2f7", "window": "#14171f", "base": "rgba(44,48,58,0.86)", "alt": "rgba(52,56,66,0.86)",
        "border": "rgba(255,255,255,0.14)", "button": "rgba(255,255,255,0.08)", "hover": "rgba(255,255,255,0.16)",
        "grid": "rgba(255,255,255,0.08)", "header": "rgba(52,56,66,0.95)", "header_border": "rgba(255,255,255,0.08)",
        "muted": "#a1a1aa", "card": "rgba(40,44,54,0.62)", "card_border": "rgba(255,255,255,0.10)",
        "disabled_text": "#5c6672", "disabled_bg": "rgba(255,255,255,0.04)", "tooltip": "#2c3140",
        "detail": "rgba(44,48,58,0.80)", "placeholder": "#7c7c85", "selection": "#0a84ff",
        "bg_top": "#121826", "bg_mid": "#17142a", "bg_bottom": "#0f1d1d",
        "side": "rgba(20,22,30,0.88)", "side_rgb": "20,22,30", "side_text": "#f2f2f7",
        "side_muted": "#a1a1aa", "side_hover": "rgba(255,255,255,0.08)", "side_button": "rgba(255,255,255,0.08)",
        "side_line": "rgba(255,255,255,0.06)", "progress": "#ffd479",
        "accent": "#0a84ff", "accent_hover": "#409cff", "danger": "#ff453a", "shadow": "rgba(0,0,0,0.35)",
        "dialog": "#1c2029", "solid": "#1f232c",
    },
}

APP_QSS = """
* { font-family: FONT_STACK; font-size: FONT_SIZEpx; }
QWidget { color: {text}; }
QMainWindow { background: {bg_top}; }
QMainWindow[glass="true"] { background: transparent; }
QDialog#glassWindow, QWidget#mainArea {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {bg_top}, stop:0.55 {bg_mid}, stop:1 {bg_bottom}); }
QDialog, QProgressDialog, QMessageBox { background: {dialog}; }
QStackedWidget, QStackedWidget > QWidget, QWidget#dashBody { background: transparent; }
QScrollArea { background: transparent; border: none; }
QScrollArea > QWidget > QWidget { background: transparent; }
QDialog QScrollArea > QWidget > QWidget { background: {dialog}; }
QWidget#side { background: {side}; border-right: 1px solid {side_line}; }
QLabel#brand { color: {side_text}; font-size: H1_SIZEpx; font-weight: bold; padding: 18px 18px 0 18px; }
QLabel#brandSub { color: {side_muted}; padding: 0 18px 8px 18px; }
QListWidget#nav { background: transparent; color: {side_text}; border: none; font-size: NAV_SIZEpx; outline: 0;
    padding: 8px 6px; }
QListWidget#nav::item { padding: 11px 14px; margin: 2px 4px; border-radius: 10px; }
QListWidget#nav::item:hover { background: {side_hover}; }
QListWidget#nav::item:selected { background: {accent}; color: white; font-weight: bold; }
QLabel#who { color: {side_text}; padding: 10px 14px; }
QLabel#progress { color: {progress}; padding: 6px 14px; }
QPushButton#logout, QPushButton#shift { background: {side_button}; color: {side_text}; border: none; padding: 10px;
    margin: 0 10px 6px 10px; border-radius: 10px; }
QPushButton#logout { margin-bottom: 12px; }
QPushButton#logout:hover, QPushButton#shift:hover { background: {accent}; color: white; }
QPushButton { padding: 6px 16px; border-radius: 9px; border: 1px solid {border}; background: {button}; }
QPushButton:hover { background: {hover}; border-color: {accent}; }
QPushButton:pressed { background: {border}; }
QPushButton[kind="primary"] { background: {accent}; color: white; border: 1px solid {accent}; }
QPushButton[kind="primary"]:hover { background: {accent_hover}; }
QPushButton[kind="danger"] { background: {danger}; color: white; border: 1px solid {danger}; }
QPushButton:disabled { color: {disabled_text}; background: {disabled_bg}; border-color: {border}; }
QLineEdit, QComboBox, QDateEdit, QTimeEdit, QSpinBox, QPlainTextEdit, QTextEdit { padding: 5px 8px;
    border: 1px solid {border}; border-radius: 8px; background: {base}; color: {text};
    selection-background-color: {selection}; }
QLineEdit:focus, QComboBox:focus, QDateEdit:focus, QSpinBox:focus, QPlainTextEdit:focus, QTextEdit:focus {
    border: 1px solid {accent}; }
QComboBox QAbstractItemView { background: {solid}; color: {text}; selection-background-color: {selection};
    border: 1px solid {border}; }
QTableWidget, QTableView, QListWidget, QTreeWidget { background: {base}; alternate-background-color: {alt};
    gridline-color: {grid}; color: {text}; border: 1px solid {card_border}; border-radius: 10px;
    selection-background-color: {selection}; selection-color: white; }
QHeaderView { background: transparent; }
QTableWidget::indicator { width: 16px; height: 16px; border-radius: 4px; }
QTableWidget::indicator:unchecked { background: {solid}; border: 1px solid {muted}; }
QTableWidget::indicator:checked { background: {accent}; border: 1px solid {accent}; }
QHeaderView::section { background: {header}; color: {muted}; padding: 6px 4px; border: none;
    border-bottom: 1px solid {header_border}; font-weight: bold; }
QTableCornerButton::section { background: {header}; border: none; }
QLabel#banner { background: rgba(255,59,48,0.92); color: white; padding: 10px 14px; font-weight: bold;
    border-radius: 10px; }
QLabel#h1 { font-size: H1_SIZEpx; font-weight: bold; }
QLabel#cardTitle { font-size: CARD_SIZEpx; font-weight: bold; }
QLabel#muted { color: {muted}; }
QLabel#detail { background: {detail}; border: 1px solid {card_border}; padding: 8px; border-radius: 10px; }
QFrame#card { background: {card}; border: 1px solid {card_border}; border-radius: 16px; }
QGroupBox { background: {card}; border: 1px solid {card_border}; border-radius: 12px; margin-top: 16px;
    padding-top: 8px; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; }
QTabWidget::pane { background: {card}; border: 1px solid {card_border}; border-radius: 12px; top: -1px; }
QTabBar::tab { background: transparent; color: {muted}; padding: 7px 16px; margin-right: 2px;
    border-top-left-radius: 9px; border-top-right-radius: 9px; }
QTabBar::tab:selected { background: {card}; color: {text}; font-weight: bold; }
QTabBar::tab:hover { color: {text}; }
QSplitter::handle { background: transparent; }
QCalendarWidget QWidget { background: {solid}; color: {text}; }
QToolTip { color: {text}; background: {tooltip}; border: 1px solid {border}; border-radius: 6px; padding: 4px; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: {border}; border-radius: 4px; min-height: 30px; }
QScrollBar::handle:vertical:hover { background: {muted}; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal { background: {border}; border-radius: 4px; min-width: 30px; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
"""


def build_qss(font_size=14, theme="light"):
    t = THEMES.get(theme, THEMES["light"])
    qss = (APP_QSS.replace("FONT_STACK", FONT_STACK).replace("FONT_SIZE", str(font_size))
           .replace("NAV_SIZE", str(font_size + 1)).replace("H1_SIZE", str(font_size + 6))
           .replace("CARD_SIZE", str(font_size + 2)))
    for k, v in t.items():
        qss = qss.replace("{" + k + "}", v)
    return qss


def build_palette(theme="light"):
    from PySide6.QtGui import QColor, QPalette
    t = THEMES.get(theme, THEMES["light"])
    p = QPalette()
    colors = {
        # 調色盤只能用不透明色（半透明只用在樣式表）
        QPalette.Window: t["window"], QPalette.WindowText: t["text"], QPalette.Base: t["solid"],
        QPalette.AlternateBase: t["window"], QPalette.Text: t["text"], QPalette.Button: t["solid"],
        QPalette.ButtonText: t["text"], QPalette.ToolTipBase: t["tooltip"], QPalette.ToolTipText: t["text"],
        QPalette.PlaceholderText: t["placeholder"], QPalette.Highlight: t["selection"],
        QPalette.HighlightedText: "#ffffff", QPalette.Link: "#409cff" if theme == "dark" else "#0071e3",
        QPalette.BrightText: "#ffffff",
    }
    for role, c in colors.items():
        p.setColor(role, QColor(c))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, QColor(t["disabled_text"]))
    return p


def side_qss(theme, alpha):
    """左側選單自己的背景（只改這一個元件，調透明度時不用重新套用整個程式的樣式）。"""
    t = THEMES.get(theme, THEMES["light"])
    return f"QWidget#side {{ background: rgba({t['side_rgb']},{alpha}); border-right: 1px solid {t['side_line']}; }}"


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
