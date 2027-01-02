"""Student Class System 核心套件：不依賴 UI，所有業務規則都在這裡。"""
APP_NAME = "Student system of Music center"   # 產品名稱（視窗標題、安裝檔、捷徑）
APP_SHORT = "SSMC"
__version__ = "1.1.10"
DEVELOPER = "潘宇綸"                 # 設定頁「關於」與系統管理「授權」顯示的開發者
DEVELOPER_EMAIL = "allencreeperqq@gmail.com"
RED = "#c0392b"                     # 「開發者已經停止更新維護該系統」等文字的紅色


def developer_html():
    return f"開發者：<b>{DEVELOPER}</b>（<a href='mailto:{DEVELOPER_EMAIL}'>{DEVELOPER_EMAIL}</a>）"
