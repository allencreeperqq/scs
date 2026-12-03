"""報表 PDF 密碼（管理員層級）。

・所有月報 PDF（含 history 每月自動總表）都用這組密碼加密，開啟 PDF 時要輸入
・只有管理員、最高管理員可以設定、變更、查看；設定或查看前要再輸入自己的登入密碼
・職員仍可匯出報表，但打不開（要交給管理員看）
・改密碼後，舊的 PDF 仍是舊密碼：保留歷次密碼與設定日期，管理員可在「查看密碼」找到
・尚未設定密碼前，月報不能匯出、history 自動總表會等設定好才補做

注意：密碼必須能還原（每月自動匯出時要用），因此以混淆方式存在資料庫，不是雜湊。
在資料庫加密（審查報告 #1）完成前，懂資料庫工具又拿得到檔案的人仍可能取出。
"""
import base64
import hashlib
import json

from .. import audit, clock
from ..auth import reauthenticate, require
from ..db import get_setting, set_setting, transaction
from ..errors import ValidationError
from ._base import begin

PERM = "report_password"
KEY = "report_pdf_password"
MIN_LEN = 6
_MASK = hashlib.sha256(b"DreamON report password v1").digest()


def _obf(text):
    raw = text.encode("utf-8")
    return base64.b64encode(bytes(b ^ _MASK[i % 32] for i, b in enumerate(raw))).decode()


def _deobf(blob):
    raw = base64.b64decode(blob)
    return bytes(b ^ _MASK[i % 32] for i, b in enumerate(raw)).decode("utf-8")


def _history(conn):
    try:
        return json.loads(get_setting(conn, KEY) or "[]")
    except ValueError:
        return []


def is_set(conn):
    return bool(_history(conn))


def current(conn):
    """目前的報表密碼（給匯出 PDF 用）；尚未設定回傳 None。"""
    h = _history(conn)
    return _deobf(h[-1]["pw"]) if h else None


def info(conn):
    """不含密碼本身：是否已設定、設定時間、設定者。"""
    h = _history(conn)
    if not h:
        return None
    return {"set_at": h[-1]["at"], "set_by": h[-1]["by"], "count": len(h)}


def set_password(conn, session, new_password, login_password, now=None):
    now = begin(conn, session, PERM, now)
    reauthenticate(conn, session, login_password)
    pw = (new_password or "").strip()
    if len(pw) < MIN_LEN:
        raise ValidationError(f"報表密碼至少 {MIN_LEN} 個字")
    if pw != new_password:
        raise ValidationError("報表密碼前後不可以有空白")
    h = _history(conn)
    if h and _deobf(h[-1]["pw"]) == pw:
        raise ValidationError("新密碼和目前的報表密碼相同")
    with transaction(conn):
        h.append({"at": clock.ts(now), "by": session.display_name, "pw": _obf(pw)})
        set_setting(conn, KEY, json.dumps(h, ensure_ascii=False))
        audit.log(conn, session.user_id, "report.password_set", after={"count": len(h)},
                  summary=("變更" if len(h) > 1 else "設定") + "報表 PDF 密碼", now=now)


def reveal(conn, session, login_password, now=None):
    """管理員以上查看歷次報表密碼（新的在前）：[(設定時間, 設定者, 密碼)]。會留下稽核紀錄。"""
    now = now or clock.now()
    require(session, PERM)
    reauthenticate(conn, session, login_password)
    with transaction(conn):
        audit.log(conn, session.user_id, "report.password_view", now=now)
    return [(x["at"], x["by"], _deobf(x["pw"])) for x in reversed(_history(conn))]
