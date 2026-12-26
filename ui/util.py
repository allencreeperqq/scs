from PySide6.QtWidgets import QDialog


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


class Dialog(QDialog):
    """本程式所有對話框的基底：打開時若比螢幕大，自動縮到螢幕裡並置中（見 fit_window）。

    v1.1.9：原本用裝在整個程式上的事件過濾器，每個畫面事件都要呼叫一次 Python，日曆因此變慢。
    """

    def showEvent(self, ev):
        fit_window(self)
        super().showEvent(ev)


SCREEN_MARGIN = 0.96


def fit_window(w, margin=SCREEN_MARGIN):
    """把視窗縮到螢幕可用範圍內（只縮小），並確保整個視窗都在螢幕裡（1366×768 小筆電、125%／150% 縮放）。回傳是否有調整。"""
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
