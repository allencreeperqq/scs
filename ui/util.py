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
