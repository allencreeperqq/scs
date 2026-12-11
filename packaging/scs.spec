# PyInstaller 設定：產生 dist/SCS/，再由 Inno Setup 做成安裝檔。
#   pyinstaller --noconfirm packaging/scs.spec
#
# 兩層結構（為了「更新包」不必重新安裝）：
#   SCS.exe ＝ packaging/launcher.py ＋ Python／Qt／cryptography 等執行環境
#   _internal/code/ ＝ 程式碼 scs/、ui/、app.py（原始檔，更新包可以替換）
# 程式碼本身不放進 SCS.exe，但仍讓 PyInstaller 分析它，確保用到的套件都被打包。
# 注意：tools/（授權工具、示範資料）與 tests/ 絕對不可打包給門市。
import shutil
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).parent
STAGE = Path(workpath) / "code_stage"

# 把程式碼複製到乾淨的暫存資料夾（排除 __pycache__）
if STAGE.exists():
    shutil.rmtree(STAGE)
for top in ("scs", "ui"):
    shutil.copytree(ROOT / top, STAGE / top, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
shutil.copy2(ROOT / "app.py", STAGE / "app.py")

QT_EXCLUDES = [
    "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineQuick",
    "PySide6.QtWebChannel", "PySide6.QtWebSockets", "PySide6.QtQml", "PySide6.QtQuick",
    "PySide6.QtQuickWidgets", "PySide6.Qt3DCore", "PySide6.QtMultimedia", "PySide6.QtCharts",
    "PySide6.QtDataVisualization", "PySide6.QtBluetooth", "PySide6.QtPositioning",
    "PySide6.QtSql", "PySide6.QtDesigner", "PySide6.QtPdf",
    "PySide6.QtPdfWidgets", "PySide6.QtOpenGLWidgets",
]
# 執行環境多帶一些常用模組，讓之後的更新包可以用到，不必重新安裝
RUNTIME_EXTRAS = [
    "PySide6.QtPrintSupport", "PySide6.QtSvg", "PySide6.QtTest",
    "csv", "zipfile", "shutil", "tempfile", "uuid", "decimal", "statistics", "zoneinfo", "difflib", "textwrap",
    "string", "itertools", "functools", "operator", "heapq", "bisect", "copy", "pprint", "logging",
    "logging.handlers", "glob", "fnmatch", "threading", "queue", "hmac", "unicodedata", "locale",
    "configparser", "cryptography.hazmat.primitives.ciphers", "xml.etree.ElementTree", "html.parser", "email", "email.mime.text", "urllib.parse",
    "importlib.resources", "math", "fractions", "calendar", "sqlite3", "json", "base64", "hashlib",
    # v1.0（RUNTIME_VERSION 2）：備份加密、DPAPI、救援碼、稽核錨點
    "cryptography.hazmat.primitives.ciphers.aead", "ctypes", "ctypes.wintypes", "secrets", "struct", "winreg",
    "io", "http.client",
]

a = Analysis(
    [str(ROOT / "packaging" / "launcher.py")],
    pathex=[str(ROOT)],
    datas=[(str(STAGE), "code")],
    hiddenimports=["app"] + collect_submodules("scs") + collect_submodules("ui") + RUNTIME_EXTRAS,
    excludes=["tools", "tests", "tkinter", "pydoc"] + QT_EXCLUDES,
    noarchive=False,
)
# 程式碼不放進 SCS.exe（改由 _internal/code/ 或更新包載入）
a.pure = [m for m in a.pure if not (m[0] == "app" or m[0].split(".")[0] in ("scs", "ui", "tools", "tests"))]

pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="SCS",
    console=False,                       # 視窗程式，不跳出黑色命令列
    icon=str(ROOT / "ui" / "assets" / "scs.ico"),
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="SCS", upx=False)
