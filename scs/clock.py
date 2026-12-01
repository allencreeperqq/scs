"""時間工具。所有服務都接受 now 參數，方便測試與月報重算。"""
from datetime import date, datetime

from .config import TS_FMT


def now():
    return datetime.now().replace(microsecond=0)


def ts(dt):
    return dt.strftime(TS_FMT)


def parse_ts(s):
    return datetime.strptime(s, TS_FMT)


def parse_date(s):
    return s if isinstance(s, date) else date.fromisoformat(s)
