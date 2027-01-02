"""分級提醒（需求 6c，全部無聲）。

L0 資訊：綠色 toast，數秒後消失
L1 一般確認：藍色對話框，按「確認」
L2 重要確認：橘色對話框，需勾選「我已確認」
L3 高風險：紅色對話框，需重新輸入密碼 +（可選）輸入指定文字
"""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QLabel, QLineEdit, QVBoxLayout, QWidget)
from ui.util import Dialog

LEVEL_COLORS = {1: "#2f6fb0", 2: "#d9822b", 3: "#c0392b", "error": "#c0392b"}


class _LevelDialog(Dialog):
    def __init__(self, parent, level, title, message, detail=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(460)
        color = LEVEL_COLORS[level]
        lay = QVBoxLayout(self)
        head = QLabel(title)
        head.setStyleSheet(f"background:{color};color:white;padding:10px;font-size:16px;font-weight:bold;")
        lay.addWidget(head)
        msg = QLabel(message)
        msg.setWordWrap(True)
        msg.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(msg)
        if detail:
            d = QLabel(detail)
            d.setWordWrap(True)
            d.setObjectName("detail")          # 顏色由主題決定（淺色／午夜模式）
            lay.addWidget(d)
            d.ensurePolished()                 # 說明很長會換行時，預留足夠高度，不要被切掉（v1.1.8）
            d.setMinimumHeight(d.heightForWidth(self.minimumWidth() - 24))
        self.body = lay
        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Ok).setText("確認")
        self.buttons.button(QDialogButtonBox.Cancel).setText("取消")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

    def finish(self):
        self.body.addWidget(self.buttons)


def confirm(parent, title, message, detail=None):
    """L1"""
    d = _LevelDialog(parent, 1, title, message, detail)
    d.finish()
    return d.exec() == QDialog.Accepted


def confirm_important(parent, title, message, detail=None):
    """L2：需勾選「我已確認」。"""
    d = _LevelDialog(parent, 2, title, message, detail)
    cb = QCheckBox("我已確認以上內容無誤")
    d.body.addWidget(cb)
    d.finish()
    ok = d.buttons.button(QDialogButtonBox.Ok)
    ok.setEnabled(False)
    cb.toggled.connect(ok.setEnabled)
    return d.exec() == QDialog.Accepted


def confirm_critical(parent, title, message, detail=None, type_text=None):
    """L3：回傳輸入的密碼（取消回傳 None）。type_text 不為 None 時需另外輸入該文字。"""
    d = _LevelDialog(parent, 3, title, message, detail)
    pw = QLineEdit()
    pw.setEchoMode(QLineEdit.Password)
    pw.setPlaceholderText("請重新輸入您的登入密碼")
    d.body.addWidget(pw)
    typed = None
    if type_text:
        d.body.addWidget(QLabel(f"請輸入「{type_text}」以確認："))
        typed = QLineEdit()
        d.body.addWidget(typed)
    d.finish()
    ok = d.buttons.button(QDialogButtonBox.Ok)
    ok.setEnabled(False)

    def refresh():
        ok.setEnabled(bool(pw.text()) and (typed is None or typed.text().strip() == type_text))
    pw.textChanged.connect(refresh)
    if typed:
        typed.textChanged.connect(refresh)
    return pw.text() if d.exec() == QDialog.Accepted else None


def ask_reason(parent, title, message, detail=None, default="", placeholder="請輸入原因（必填）"):
    """課程異動用：橘色警告＋必填原因。回傳原因（取消回傳 None）。按 Enter 等於確認。"""
    d = _LevelDialog(parent, 2, title, message, detail)
    d.body.addWidget(QLabel("<b>異動原因</b>（會寫進紀錄與月報）："))
    box = QLineEdit(default)
    box.setPlaceholderText(placeholder)
    d.body.addWidget(box)
    d.finish()
    ok = d.buttons.button(QDialogButtonBox.Ok)
    ok.setEnabled(bool(default.strip()))
    box.textChanged.connect(lambda t: ok.setEnabled(bool(t.strip())))
    ok.setDefault(True)
    box.setFocus()
    box.selectAll()
    return box.text().strip() if d.exec() == QDialog.Accepted and box.text().strip() else None


def notice(parent, title, message, detail=None, red=False):
    """通知視窗，只有一個「確定」按鈕。red=True：紅色標題＋紅字（例如：開發者已經停止更新維護該系統）。"""
    if red:
        message = f"<span style='color:{LEVEL_COLORS['error']};font-weight:bold;'>{message}</span>"
    d = _LevelDialog(parent, "error" if red else 1, title, message, detail)
    d.buttons.setStandardButtons(QDialogButtonBox.Ok)
    d.buttons.button(QDialogButtonBox.Ok).setText("確定")
    d.finish()
    d.exec()


def error(parent, message, title="無法完成"):
    reasons = getattr(message, "reasons", None) or []         # 不能排課的原因有好幾個時，一行一個
    d = _LevelDialog(parent, "error", title,
                     "\n".join(f"・{r}" for r in reasons) if len(reasons) > 1 else str(message))
    d.buttons.setStandardButtons(QDialogButtonBox.Ok)
    d.buttons.button(QDialogButtonBox.Ok).setText("知道了")
    d.finish()
    d.exec()


class Toast(QLabel):
    """L0：右下角綠色提示。"""

    def __init__(self, parent: QWidget, text, ms=3000):
        super().__init__(text, parent)
        self.setStyleSheet("background:#2e8b57;color:white;padding:10px 16px;border-radius:6px;font-size:14px;")
        self.adjustSize()
        p = parent.rect()
        self.move(p.width() - self.width() - 24, p.height() - self.height() - 24)
        self.show()
        self.raise_()
        QTimer.singleShot(ms, self.deleteLater)


def info(parent, text):
    Toast(parent.window(), text)


def run(parent, fn, *args, success=None, **kwargs):
    """呼叫服務函式；業務錯誤以紅色對話框顯示。回傳 (成功與否, 結果)。"""
    from scs.errors import SCSError
    try:
        result = fn(*args, **kwargs)
    except SCSError as e:
        error(parent, e)
        return False, None
    if success:
        info(parent, success)
    return True, result
