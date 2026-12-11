"""寫入 error.log：遮蔽個資、限制大小（審查 S8）。

錯誤訊息要提供給開發者，所以寫入前把電話、身分證字號、Email 換成＊；檔案超過 1 MB 就輪替（保留 3 份）。
"""
import re
from datetime import datetime
from pathlib import Path

MAX_BYTES = 1024 * 1024
KEEP = 3
_PATTERNS = (
    re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),          # Email
    re.compile(r"\b[A-Z][12]\d{8}\b"),                                     # 身分證字號
    re.compile(r"(?<!\d)(?:\+?886[- ]?|0)9\d{2}[- ]?\d{3}[- ]?\d{3}(?!\d)"),  # 手機
    re.compile(r"(?<!\d)0\d{1,2}[- ]?\d{6,8}(?!\d)"),                       # 市話
)


def mask(text):
    for pat in _PATTERNS:
        text = pat.sub(lambda m: "＊" * len(m.group(0)), text)
    return text


def _rotate(path):
    if not path.exists() or path.stat().st_size < MAX_BYTES:
        return
    for i in range(KEEP - 1, 0, -1):
        src = path.with_name(f"{path.name}.{i}")
        if src.exists():
            src.replace(path.with_name(f"{path.name}.{i + 1}"))
    path.replace(path.with_name(f"{path.name}.1"))


def write(log_path, title, text):
    """附加一段紀錄；寫入失敗不丟錯（記錄錯誤本身不能讓程式當掉）。"""
    try:
        path = Path(log_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        _rotate(path)
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"===== {datetime.now():%Y-%m-%d %H:%M:%S} {title}\n{mask(text)}\n")
    except OSError:
        pass
