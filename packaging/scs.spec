# PyInstaller 設定：把 app.py 打包成資料夾（dist/SCS/），再由 Inno Setup 做成安裝檔。
#   pyinstaller --noconfirm packaging/scs.spec
# 注意：tools/（授權簽發工具、示範資料）絕對不可打包給門市，這裡明確排除。
from pathlib import Path

ROOT = Path(SPECPATH).parent

# 用不到的 Qt 模組，排除以縮小安裝檔
QT_EXCLUDES = [
    "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineQuick",
    "PySide6.QtWebChannel", "PySide6.QtWebSockets", "PySide6.QtQml", "PySide6.QtQuick",
    "PySide6.QtQuickWidgets", "PySide6.Qt3DCore", "PySide6.QtMultimedia", "PySide6.QtCharts",
    "PySide6.QtDataVisualization", "PySide6.QtBluetooth", "PySide6.QtPositioning",
    "PySide6.QtSql", "PySide6.QtTest", "PySide6.QtDesigner", "PySide6.QtPdf",
    "PySide6.QtPdfWidgets", "PySide6.QtSvgWidgets", "PySide6.QtOpenGLWidgets",
]

a = Analysis(
    [str(ROOT / "app.py")],
    pathex=[str(ROOT)],
    datas=[
        (str(ROOT / "scs" / "schema.sql"), "scs"),
        (str(ROOT / "ui" / "assets"), "ui/assets"),
    ],
    hiddenimports=[],
    excludes=["tools", "tests", "tkinter", "unittest", "pydoc"] + QT_EXCLUDES,
    noarchive=False,
)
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
