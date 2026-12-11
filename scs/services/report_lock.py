"""報表 PDF 密碼＝最高管理員的登入密碼。

・所有月報 PDF（含 history 每月自動總表）都加密，開啟時要輸入「最高管理員的登入密碼」
・職員、管理員仍可匯出報表，但要最高管理員的密碼才打得開
・資料庫裡不存密碼本身：只在知道密碼的時候（建立最高管理員、最高管理員登入、改密碼、用重設檔重設）
  產生一組 PDF 加密金鑰存起來（scs.pdfcrypt.make_keys），之後每次匯出、每月自動匯出都用這組金鑰
・最高管理員改密碼後，之後的報表用新密碼；以前匯出的 PDF 仍是當時的密碼
・從 v0.7 升級：最高管理員登入一次之前還沒有金鑰 → 月報不能匯出、history 自動總表會等金鑰產生後才補做

v0.7 曾使用「管理員自訂的共用報表密碼」：舊設定保留，管理員以上仍可查看（用來打開 v0.7 匯出的舊 PDF）。
"""
import base64
import hashlib
import json

from .. import audit, clock, pdfcrypt
from ..auth import reauthenticate, require
from ..db import get_setting, set_setting, transaction

PERM = "report_password"                 # 管理員以上：查看 v0.7 的舊報表密碼
KEY = "report_pdf_keys"
LEGACY_KEY = "report_pdf_password"
_MASK = hashlib.sha256(b"DreamON report password v1").digest()


def _xor(raw):
    return bytes(b ^ _MASK[i % 32] for i, b in enumerate(raw))


def _deobf(blob):
    return _xor(base64.b64decode(blob)).decode("utf-8")


def _stored(conn):
    try:
        d = json.loads(get_setting(conn, KEY) or "null")
        return d if isinstance(d, dict) else None
    except ValueError:
        return None


def keys(conn):
    """目前的 PDF 加密金鑰（給 ui.pdf.html_to_pdf 用）；最高管理員還沒登入過回傳 None。"""
    d = _stored(conn)
    if not d:
        return None
    try:
        k = {f: bytes.fromhex(d[f]) for f in pdfcrypt.KEY_FIELDS if f != "file_key"}
        k["file_key"] = _xor(bytes.fromhex(d["fk"]))
    except (KeyError, ValueError, TypeError):
        return None
    return k


def is_set(conn):
    return keys(conn) is not None


def info(conn):
    """目前金鑰是什麼時候依最高管理員的密碼產生的。"""
    d = _stored(conn)
    return {"set_at": d.get("at")} if d and is_set(conn) else None


def sync_root_password(conn, password, actor_id=None, now=None):
    """最高管理員的密碼已知時呼叫（建立帳號、登入、改密碼、重設）。

    密碼和目前金鑰相符就不做事；不相符（或還沒有金鑰）就用這個密碼產生新金鑰。回傳是否有更新。
    """
    current = keys(conn)
    if current and pdfcrypt.keys_match(current, password):
        return False
    try:
        k = pdfcrypt.make_keys(password)
    except ValueError:                 # 密碼太短（舊帳號）：不更新，報表沿用原本的金鑰
        return False
    now = now or clock.now()
    d = {f: k[f].hex() for f in pdfcrypt.KEY_FIELDS if f != "file_key"}
    d["fk"] = _xor(k["file_key"]).hex()
    d["at"] = clock.ts(now)
    with transaction(conn):
        set_setting(conn, KEY, json.dumps(d))
        audit.log(conn, actor_id, "report.key_update",
                  summary="報表 PDF 改用最高管理員的新密碼加密" if current else None, now=now)
    return True


# ---------- v0.7 的舊共用報表密碼（只能查看） ----------

def _legacy(conn):
    try:
        h = json.loads(get_setting(conn, LEGACY_KEY) or "[]")
        return h if isinstance(h, list) else []
    except ValueError:
        return []


def has_legacy(conn):
    return bool(_legacy(conn))


def reveal_legacy(conn, session, login_password, now=None):
    """管理員以上查看 v0.7 用過的報表密碼（新的在前）：[(設定時間, 設定者, 密碼)]。會留下稽核紀錄。"""
    now = now or clock.now()
    require(session, PERM)
    reauthenticate(conn, session, login_password)
    with transaction(conn):
        audit.log(conn, session.user_id, "report.password_view", now=now)
    return [(x["at"], x["by"], _deobf(x["pw"])) for x in reversed(_legacy(conn))]
