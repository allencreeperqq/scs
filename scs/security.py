"""密碼雜湊（scrypt，Python 內建）。

v1.0 起新雜湊用 N=2^16（約 64 MB 記憶體、櫃台電腦約 0.1–0.3 秒）；雜湊字串帶參數，舊的 2^14 雜湊仍可驗證，
登入成功時自動換成新參數（needs_rehash）。
"""
import base64
import hashlib
import hmac
import os

_N, _R, _P, _DKLEN = 2**16, 8, 1, 32
_MAXMEM = 256 * 1024 * 1024


def hash_password(password: str) -> str:
    if len(password) < 8:
        from .errors import ValidationError
        raise ValidationError("密碼至少需要 8 個字元")
    salt = os.urandom(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=_DKLEN, maxmem=_MAXMEM)
    return "scrypt${}${}${}${}".format(
        _N, _R, base64.b64encode(salt).decode(), base64.b64encode(dk).decode()
    )


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, salt_b64, dk_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        salt, expected = base64.b64decode(salt_b64), base64.b64decode(dk_b64)
        dk = hashlib.scrypt(password.encode(), salt=salt, n=int(n), r=int(r), p=_P, dklen=len(expected),
                            maxmem=_MAXMEM)
        return hmac.compare_digest(dk, expected)
    except (ValueError, TypeError):
        return False


def needs_rehash(stored: str) -> bool:
    """雜湊參數比目前設定弱（舊版 2^14）→ 登入成功時重新雜湊。"""
    try:
        scheme, n, r, _, _ = stored.split("$")
        return scheme != "scrypt" or int(n) < _N or int(r) < _R
    except (ValueError, TypeError):
        return True


_DUMMY = None


def burn_time(password: str):
    """帳號不存在時也跑一次同樣成本的 scrypt，讓回應時間一致（不能用時間判斷帳號是否存在）。"""
    global _DUMMY
    if _DUMMY is None or not _DUMMY.split("$")[1] == str(_N):
        _DUMMY = hash_password("dummy-password-for-timing")
    verify_password(password or "", _DUMMY)
