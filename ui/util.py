def clear_layout(layout):
    """立即移除版面中的所有元件（deleteLater 只會延後刪除，舊畫面會暫時重疊）。"""
    while layout.count():
        item = layout.takeAt(0)
        w = item.widget()
        if w is not None:
            w.setParent(None)
            w.deleteLater()
        elif item.layout() is not None:
            clear_layout(item.layout())


def enter_confirms(ok_button, *other_buttons):
    """讓 Enter 鍵等於按「確定／儲存」。

    Qt 對話框沒指定預設按鈕時，會把第一個按鈕（通常是「取消」）當成預設，按 Enter 就直接關掉；
    這裡明確指定確定鈕為預設，其他按鈕不搶 Enter。
    """
    for b in other_buttons:
        b.setAutoDefault(False)
        b.setDefault(False)
    ok_button.setAutoDefault(True)
    ok_button.setDefault(True)


class FitToScreen:
    """v1.1.4：任何視窗打開時，若比螢幕可用範圍大（例如 1366×768 小筆電、或 125%／150% 螢幕縮放），
    自動縮到螢幕裡並置中，避免標題列或「確定」鈕跑到螢幕外面。只縮小、不放大。

    用法：app.installEventFilter(FitToScreen.install())（app.py）。
    """
    MARGIN = 0.96

    @staticmethod
    def install():
        from PySide6.QtCore import QEvent, QObject

        class _Filter(QObject):
            def eventFilter(self, obj, ev):
                if ev.type() == QEvent.Show and getattr(obj, "isWindow", None) and obj.isWindow():
                    from PySide6.QtWidgets import QDialog, QMainWindow
                    if isinstance(obj, (QDialog, QMainWindow)):
                        fit_window(obj)
                return False
        return _Filter()


def fit_window(w, margin=FitToScreen.MARGIN):
    """把視窗縮到螢幕可用範圍內（只縮小），並確保整個視窗都在螢幕裡。回傳是否有調整。"""
    from PySide6.QtGui import QGuiApplication
    screen = w.screen() or QGuiApplication.primaryScreen()
    if screen is None:
        return False
    avail = screen.availableGeometry()
    max_w, max_h = int(avail.width() * margin), int(avail.height() * margin)
    frame = w.frameGeometry()
    extra_w, extra_h = frame.width() - w.width(), frame.height() - w.height()   # 標題列與邊框
    changed = False
    if w.width() + extra_w > max_w or w.height() + extra_h > max_h:
        w.resize(min(w.width(), max_w - extra_w), min(w.height(), max_h - extra_h))
        changed = True
    g = w.frameGeometry()
    x = min(max(g.x(), avail.x()), avail.right() - g.width() + 1)
    y = min(max(g.y(), avail.y()), avail.bottom() - g.height() + 1)
    if changed or (x, y) != (g.x(), g.y()):
        w.move(max(x, avail.x()), max(y, avail.y()))
        changed = True
    return changed
