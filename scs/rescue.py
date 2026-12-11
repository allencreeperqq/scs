"""最高管理員救援碼（契約第一條第六項、第六條第三項）。

・建立最高管理員時產生一組救援碼，只顯示一次，請使用者抄下保管；資料庫只存雜湊（scrypt），不存救援碼本身
・從舊版升級（沒有救援碼）：最高管理員下次登入時產生並顯示
・忘記密碼：登入畫面「忘記最高管理員密碼？」→ 輸入救援碼＋新密碼即可自行重設；用過的救援碼作廢，馬上換一組新的
・救援碼也遺失：仍可向開發者申請綁定本機的重設檔（scs.license.reset_root_password）
・最高管理員可隨時重新產生（要輸入登入密碼）；連續輸錯會逐次加長等待時間
・重設後，以前加密的報表仍要用當時的密碼開啟（契約第六條第四項）
"""
import json
import secrets
from datetime import timedelta

from . import audit, clock
from .db import get_setting, set_setting, transaction
from .errors import AuthError, PermissionDenied, ValidationError
from .security import hash_password, verify_password

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"     # 去掉容易看錯的 I、O、0、1
GROUPS, GROUP_LEN = 4, 5                          # 20 個字，約 100 位元
KEY = "root_rescue"
FAIL_KEY = "root_rescue_failures"
FREE_TRIES = 5
MAX_WAIT = timedelta(hours=1)


def _normalize(code):
    return "".join(ch for ch in (code or "").upper() if ch not in " -\t\r\n")


def _new_code():
    raw = "".join(secrets.choice(ALPHABET) for _ in range(GROUPS * GROUP_LEN))
    return "-".join(raw[i:i + GROUP_LEN] for i in range(0, len(raw), GROUP_LEN))


def _stored(conn):
    try:
        d = json.loads(get_setting(conn, KEY) or "null")
        return d if isinstance(d, dict) and d.get("hash") else None
    except ValueError:
        return None


def has_code(conn):
    return _stored(conn) is not None


def info(conn):
    d = _stored(conn)
    return {"created_at": d.get("at")} if d else None


def _root(conn):
    row = conn.execute("SELECT id, display_name FROM users WHERE role = 'admin'").fetchone()
    if row is None:
        raise ValidationError("系統還沒有最高管理員")
    return row


def issue(conn, actor_id=None, now=None, summary="產生最高管理員救援碼"):
    """產生新的救援碼（舊的作廢），回傳救援碼本身——只有這一次拿得到，請立刻顯示給使用者抄下。"""
    now = now or clock.now()
    code = _new_code()
    with transaction(conn):
        set_setting(conn, KEY, json.dumps({"hash": hash_password(_normalize(code)), "at": clock.ts(now)}))
        audit.log(conn, actor_id, "user.rescue_issue", summary=summary, now=now)
    return code


def regenerate(conn, session, login_password, now=None):
    """最高管理員重新產生救援碼（例如救援碼可能被別人看到）。"""
    from .auth import reauthenticate
    if not session.is_admin:
        raise PermissionDenied("只有最高管理員可以重新產生救援碼")
    reauthenticate(conn, session, login_password)
    return issue(conn, session.user_id, now, "最高管理員重新產生救援碼（舊的救援碼作廢）")


def _failures(conn):
    try:
        return json.loads(get_setting(conn, FAIL_KEY) or "{}")
    except ValueError:
        return {}


def reset_with_code(conn, code, new_password, now=None):
    """用救援碼重設最高管理員密碼。成功回傳「新的救援碼」（舊的已作廢）。"""
    from .auth import _root_password_known, _set_password_raw
    now = now or clock.now()
    root = _root(conn)
    d = _stored(conn)
    if d is None:
        raise ValidationError("這台電腦還沒有救援碼，請向開發者申請重設檔")
    f = _failures(conn)
    if f.get("until") and clock.parse_ts(f["until"]) > now:
        raise AuthError(f"救援碼輸錯太多次，請在 {f['until'][11:19]} 之後再試")
    if not verify_password(_normalize(code), d["hash"]):
        n = int(f.get("count", 0)) + 1
        until = None
        if n >= FREE_TRIES:
            until = clock.ts(now + min(MAX_WAIT, timedelta(seconds=15 * 2 ** (n - FREE_TRIES))))
        with transaction(conn):
            set_setting(conn, FAIL_KEY, json.dumps({"count": n, "until": until}))
            audit.log(conn, None, "user.rescue_failed", "user", root["id"], after={"count": n}, now=now)
        raise AuthError("救援碼不正確")
    hash_password(new_password)              # 先檢查新密碼格式（至少 8 字），不符合就不要用掉救援碼
    with transaction(conn):
        _set_password_raw(conn, root["id"], new_password)
        set_setting(conn, FAIL_KEY, "{}")
        audit.log(conn, None, "user.root_rescue", "user", root["id"],
                  summary=f"使用救援碼重設最高管理員（{root['display_name']}）的密碼", now=now)
        new_code = issue(conn, None, now, "救援碼已使用，自動產生新的救援碼")
    _root_password_known(conn, new_password, root["id"], now)
    return new_code
