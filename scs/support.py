"""開發者備援帳號（v1.1.0）：門市忘記帳號或密碼時，開發者遠端協助進入「帳號救援」選單。

・登入畫面的帳號輸入 dreamon（不分大小寫），按登入後貼上開發者給的「備援金鑰」
・備援金鑰由開發者用授權工具輸入門市的機器碼產生：只能在那一台電腦使用、有效期限預設 24 小時、只能用一次
・金鑰是開發者私鑰的簽章（scs/keycode.py），程式碼公開也偽造不了；資料庫裡沒有任何「萬用密碼」
・進入後只能做帳號救援：修改任何帳號的登入帳號與密碼、重新啟用帳號、解除登入鎖定，不能操作其他資料
・每一個動作都寫進稽核紀錄與月報摘要（「開發者備援帳號：…」）

最高管理員自己的救援碼（scs/rescue.py）仍然可用，不必找開發者。
"""
import json
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from . import audit, clock, keycode
from .db import get_setting, set_setting, transaction
from .errors import AuthError, ValidationError

USERNAME = "dreamon"                 # 保留給開發者備援帳號，門市不能建立同名帳號
DEFAULT_HOURS = 24
USED_KEY = "support_used_nonces"


def is_support_username(username):
    return (username or "").strip().lower() == USERNAME


@dataclass(frozen=True)
class SupportGrant:
    """通過備援金鑰驗證後拿到的「通行證」，只存在記憶體裡（關掉視窗就失效）。"""
    nonce: str
    expires_at: datetime


def new_key(private_key, machine, hours=DEFAULT_HOURS, now=None):
    """開發端：產生備援金鑰。回傳 (金鑰文字, 到期時間)。"""
    if not machine or len(machine) != 16:
        raise ValueError("機器碼應為 16 碼")
    now = now or datetime.now()
    expires = (now + timedelta(hours=hours)).replace(second=0, microsecond=0)
    return keycode.make(private_key, keycode.SUPPORT, machine.lower(),
                        keycode.support_data(expires, secrets.token_bytes(4))), expires


def unlock(conn, key, now=None, public_key_b64=None, this_machine=None):
    """驗證備援金鑰並用掉它（一次性）。成功回傳 SupportGrant。"""
    from .license import PUBLIC_KEY_B64, machine_id
    now = now or clock.now()
    pub = public_key_b64 if public_key_b64 is not None else PUBLIC_KEY_B64
    try:
        data = keycode.verify(pub, key, keycode.SUPPORT, this_machine or machine_id())
    except keycode.KeyFormatError as e:
        raise AuthError(str(e)) from None
    if data is None:
        with transaction(conn):
            audit.log(conn, None, "support.failed", after={"reason": "金鑰不符"}, now=now)
        raise AuthError("備援金鑰不正確：不是發給這台電腦的金鑰，或複製時有字打錯")
    expires, nonce = keycode.support_fields(data)
    if now > expires:
        raise AuthError(f"這組備援金鑰已經在 {expires:%Y-%m-%d %H:%M} 過期，請向開發者重新申請")
    used = json.loads(get_setting(conn, USED_KEY, "[]"))
    if nonce in used:
        raise AuthError("這組備援金鑰已經用過了，每組只能用一次，請向開發者重新申請")
    with transaction(conn):
        set_setting(conn, USED_KEY, json.dumps((used + [nonce])[-500:]))
        audit.log(conn, None, "support.login", after={"nonce": nonce, "expires_at": clock.ts(expires)},
                  summary="開發者備援帳號登入（帳號救援）", now=now)
    return SupportGrant(nonce, expires)


def _check(grant, now):
    if not isinstance(grant, SupportGrant) or now > grant.expires_at + timedelta(hours=1):
        raise AuthError("開發者備援登入已失效，請重新登入")


def list_accounts(conn, grant, now=None):
    _check(grant, now or clock.now())
    return conn.execute("SELECT id, username, display_name, role, is_active, locked_until FROM users "
                        "ORDER BY CASE role WHEN 'admin' THEN 0 WHEN 'manager' THEN 1 ELSE 2 END, id").fetchall()


def update_account(conn, grant, user_id, new_username=None, new_password=None, now=None):
    """修改帳號（登入名稱）與／或密碼；同時重新啟用帳號、解除登入鎖定。回傳摘要文字。"""
    from .auth import ROLE_LABELS, _root_password_known, _set_password_raw
    from .security import hash_password
    now = now or clock.now()
    _check(grant, now)
    row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if row is None:
        raise ValidationError("找不到這個帳號")
    new_username = (new_username or "").strip()
    changes = []
    if new_username and new_username != row["username"]:
        if is_support_username(new_username):
            raise ValidationError(f"「{USERNAME}」是保留給開發者備援的帳號名稱，請換一個")
        if conn.execute("SELECT 1 FROM users WHERE username = ? AND id != ?", (new_username, user_id)).fetchone():
            raise ValidationError("這個帳號名稱已經有人使用")
        changes.append(f"帳號 {row['username']} → {new_username}")
    if new_password:
        hash_password(new_password)              # 先檢查密碼格式（至少 8 字）
        changes.append("重設密碼")
    if not row["is_active"]:
        changes.append("重新啟用帳號")
    if not changes and not row["locked_until"]:
        raise ValidationError("沒有要修改的內容")
    who = f"{ROLE_LABELS[row['role']]}「{row['display_name']}」"
    summary = f"開發者備援帳號：{who} " + ("、".join(changes) if changes else "解除登入鎖定")
    with transaction(conn):
        if new_username and new_username != row["username"]:
            conn.execute("UPDATE users SET username = ? WHERE id = ?", (new_username, user_id))
        if new_password:
            _set_password_raw(conn, user_id, new_password)
        conn.execute("UPDATE users SET is_active = 1, failed_logins = 0, locked_until = NULL WHERE id = ?",
                     (user_id,))
        audit.log(conn, None, "support.account_update", "user", user_id,
                  before={"username": row["username"], "is_active": row["is_active"]},
                  after={"username": new_username or row["username"], "password_reset": bool(new_password),
                         "nonce": grant.nonce}, summary=summary, now=now)
    if new_password and row["role"] == "admin":
        _root_password_known(conn, new_password, user_id, now)
    return summary
