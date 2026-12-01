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
