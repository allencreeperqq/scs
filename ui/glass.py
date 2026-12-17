"""側邊欄真正的毛玻璃（v1.1.5）：透出後面的桌面與視窗，並做模糊。

只用 Windows 內建的 DWM／user32，不需要另外安裝任何東西：
・Windows 11 22H2 以上（組建 22621+）：DwmSetWindowAttribute(DWMWA_SYSTEMBACKDROP_TYPE = 壓克力)
・Windows 10 1809 以上、Windows 11 21H2：SetWindowCompositionAttribute(ACCENT_ENABLE_BLURBEHIND)
  （不用 Win10 的「壓克力」模式：那個在拖曳視窗時會卡頓）

做法：主視窗設成透明背景（WA_TranslucentBackground，必須在視窗建立前設定），右邊工作區自己畫不透明的漸層，
只有左側選單用半透明顏色，所以只有側邊欄透出模糊的桌面。
任何一步失敗（遠端桌面、舊顯示卡、非 Windows）就回傳 False，側邊欄改成不透明，畫面和以前一樣。
環境變數 SSMC_NO_GLASS=1 可以完全關閉（萬一某台電腦顯示異常）。
"""
import ctypes
import os
import sys

WIN11_BACKDROP_BUILD = 22621        # Windows 11 22H2：系統背景材質 API
WIN10_BLUR_BUILD = 17763            # Windows 10 1809


def supported():
    """這台電腦能不能做真正的背景模糊（要在建立主視窗前判斷）。"""
    if sys.platform != "win32" or os.environ.get("SSMC_NO_GLASS"):
        return False
    from PySide6.QtGui import QGuiApplication
    if QGuiApplication.platformName() != "windows":       # 自動測試的 offscreen 等
        return False
    try:
        return sys.getwindowsversion().build >= WIN10_BLUR_BUILD
    except AttributeError:
        return False


class _Margins(ctypes.Structure):
    _fields_ = [("left", ctypes.c_int), ("right", ctypes.c_int), ("top", ctypes.c_int), ("bottom", ctypes.c_int)]


class _AccentPolicy(ctypes.Structure):
    _fields_ = [("state", ctypes.c_int), ("flags", ctypes.c_int), ("color", ctypes.c_uint),
                ("animation", ctypes.c_int)]


class _CompositionData(ctypes.Structure):
    _fields_ = [("attribute", ctypes.c_int), ("data", ctypes.c_void_p), ("size", ctypes.c_size_t)]


def _dwm_set(hwnd, attr, value):
    v = ctypes.c_int(value)
    fn = ctypes.windll.dwmapi.DwmSetWindowAttribute
    fn.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
    fn.restype = ctypes.c_long
    return fn(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v)) == 0


def set_dark_titlebar(widget, dark):
    """標題列跟著午夜模式變深色（Windows 10 20H1 以上、Windows 11）。失敗就算了。"""
    if sys.platform != "win32":
        return False
    try:
        return _dwm_set(ctypes.c_void_p(int(widget.winId())), 20, 1 if dark else 0)   # DWMWA_USE_IMMERSIVE_DARK_MODE
    except (AttributeError, OSError, ValueError):
        return False


def enable(widget, dark=False):
    """對已經建立（設好 WA_TranslucentBackground）的視窗開啟背景模糊。成功回傳 True。"""
    if not supported():
        return False
    try:
        hwnd = ctypes.c_void_p(int(widget.winId()))
        build = sys.getwindowsversion().build
        set_dark_titlebar(widget, dark)
        if build >= WIN11_BACKDROP_BUILD:
            ext = ctypes.windll.dwmapi.DwmExtendFrameIntoClientArea
            ext.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Margins)]
            ext.restype = ctypes.c_long
            if ext(hwnd, ctypes.byref(_Margins(-1, -1, -1, -1))) != 0:
                return False
            return _dwm_set(hwnd, 38, 3)              # DWMWA_SYSTEMBACKDROP_TYPE = DWMSBT_TRANSIENTWINDOW（壓克力）
        accent = _AccentPolicy(3, 0, 0, 0)            # ACCENT_ENABLE_BLURBEHIND
        data = _CompositionData(19, ctypes.cast(ctypes.pointer(accent), ctypes.c_void_p),   # WCA_ACCENT_POLICY
                                ctypes.sizeof(accent))
        fn = ctypes.windll.user32.SetWindowCompositionAttribute
        fn.argtypes = [ctypes.c_void_p, ctypes.POINTER(_CompositionData)]
        fn.restype = ctypes.c_int
        return bool(fn(hwnd, ctypes.byref(data)))
    except (AttributeError, OSError, ValueError):
        return False


def side_alpha(transparency, allowed=True):
    """側邊欄不透明度（0～1）。allowed=False：視窗設了透明背景、但背景模糊沒開成功，
    這時一律不透明，避免透出沒模糊（或黑色）的背景。"""
    if not allowed:
        return 1.0
    return round(1 - max(0, min(90, transparency)) / 100, 2)
