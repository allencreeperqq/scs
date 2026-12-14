"""第二個備份位置（隨身碟、外接硬碟、NAS）的加密備份（審查 S4）。

・備份金鑰：隨機 32 bytes，用 scs.secretstore 保護存在資料庫（Windows＝DPAPI，只有這台電腦這個帳號解得開）
・另外用「最高管理員的登入密碼」經 scrypt 衍生的金鑰包一份，放進每個加密備份檔的標頭：
  電腦壞掉、在新電腦還原時，輸入「做備份當時」最高管理員的密碼即可解開
  （和報表 PDF 一樣：最高管理員改密碼後，之前的加密備份仍要用當時的密碼；同一台電腦則不需要密碼）
・格式：DRMNBK01 ＋ 標頭（JSON）＋ AES-256-GCM 分段加密（每段 1 MB，最後一段標記結尾，被截斷或竄改都會發現）
・最高管理員還沒登入過（舊版升級）時沒有密碼包裝 → 暫時照舊複製未加密檔，並提醒
・本機 backups\\ 資料夾維持未加密（同一台電腦、同一個帳號；之後資料庫整庫加密時一併處理）
"""
import base64
import hashlib
import json
import os
import struct
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import secretstore
from .db import get_setting, set_setting

MAGIC = b"DRMNBK01"
SUFFIX = ".enc"
CHUNK = 1024 * 1024
KEY = "backup_key"
WRAP = "backup_key_wrap"
_SCRYPT = {"n": 2**15, "r": 8, "p": 1}


class NeedPassword(Exception):
    """這台電腦的備份金鑰打不開這份備份：要輸入做備份當時最高管理員的密碼。"""


def _b64(b):
    return base64.b64encode(b).decode()


def _kid(key):
    return hashlib.sha256(b"kid" + key).hexdigest()[:16]


def _kek(password, salt, params=None):
    params = params or _SCRYPT
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=params["n"], r=params["r"], p=params["p"],
                          dklen=32, maxmem=256 * 1024 * 1024)


def local_key(conn, create=True):
    """這台電腦的備份金鑰；資料庫被搬到別台電腦（解不開）時重新產生。"""
    text = get_setting(conn, KEY)
    if text:
        try:
            k = secretstore.unprotect(text)
            if len(k) == 32:
                return k
        except secretstore.SecretError:
            pass
    if not create:
        return None
    k = os.urandom(32)
    set_setting(conn, KEY, secretstore.protect(k))
    set_setting(conn, WRAP, "")                  # 舊的密碼包裝屬於舊金鑰，作廢
    return k


def _wrap(conn):
    try:
        w = json.loads(get_setting(conn, WRAP) or "null")
        return w if isinstance(w, dict) and w.get("ct") else None
    except ValueError:
        return None


def _unwrap(w, password):
    params = {k: int(w.get(k, _SCRYPT[k])) for k in _SCRYPT}
    kek = _kek(password, base64.b64decode(w["salt"]), params)
    return AESGCM(kek).decrypt(base64.b64decode(w["nonce"]), base64.b64decode(w["ct"]), b"DreamON backup key")


def sync_root_password(conn, password):
    """最高管理員的密碼已知時呼叫（建立帳號、登入、改密碼、重設）：用這個密碼重新包裝備份金鑰。"""
    key = local_key(conn)
    w = _wrap(conn)
    if w and w.get("kid") == _kid(key):
        try:
            if _unwrap(w, password) == key:
                return False
        except (InvalidTag, ValueError, KeyError):
            pass
    salt, nonce = os.urandom(16), os.urandom(12)
    ct = AESGCM(_kek(password, salt)).encrypt(nonce, key, b"DreamON backup key")
    set_setting(conn, WRAP, json.dumps({"kid": _kid(key), "salt": _b64(salt), "nonce": _b64(nonce),
                                        "ct": _b64(ct), **_SCRYPT}))
    return True


def can_encrypt(conn):
    key = local_key(conn, create=False)
    w = _wrap(conn)
    return bool(key and w and w.get("kid") == _kid(key))


def is_encrypted(path):
    try:
        with open(path, "rb") as f:
            return f.read(len(MAGIC)) == MAGIC
    except OSError:
        return False


def encrypt_file(conn, src, dst):
    """把備份檔加密寫到 dst（先寫暫存檔再改名）。"""
    key = local_key(conn, create=False)
    w = _wrap(conn)
    if not (key and w and w.get("kid") == _kid(key)):
        raise OSError("還沒有備份加密金鑰（請最高管理員登入一次）")
    header = json.dumps({"v": 1, "kid": _kid(key), "wrap": w, "name": Path(src).name}).encode()
    base = os.urandom(8)
    aes = AESGCM(key)
    dst = Path(dst)
    tmp = dst.with_name(dst.name + ".tmp")
    size = Path(src).stat().st_size
    with open(src, "rb") as fin, open(tmp, "wb") as out:
        out.write(MAGIC + struct.pack(">I", len(header)) + header + base)
        i, done = 0, 0
        while True:
            chunk = fin.read(CHUNK)
            done += len(chunk)
            last = done >= size
            if not chunk and not last:          # 加密途中檔案變短：停下來，不要無限寫入空區塊
                out.close()
                tmp.unlink(missing_ok=True)
                raise OSError("備份檔在加密途中被改變（檔案變短），請再備份一次")
            ct = aes.encrypt(base + struct.pack(">I", i), chunk, struct.pack(">IB", i, last))
            out.write(struct.pack(">I", len(ct)) + ct)
            i += 1
            if last:
                break
    tmp.replace(dst)
    return dst


def decrypt_file(conn, src, dst, password=None):
    """解密到 dst。這台電腦的金鑰可以用就不需要密碼；否則要給做備份當時最高管理員的密碼（不對丟出 NeedPassword）。"""
    with open(src, "rb") as f:
        if f.read(len(MAGIC)) != MAGIC:
            raise OSError("這不是加密的備份檔")
        (hlen,) = struct.unpack(">I", f.read(4))
        header = json.loads(f.read(hlen))
        base = f.read(8)
        key = local_key(conn, create=False) if conn is not None else None
        if not key or _kid(key) != header.get("kid"):
            if not password:
                raise NeedPassword("這份備份是在別台電腦（或更換金鑰前）做的，請輸入做備份當時最高管理員的密碼")
            try:
                key = _unwrap(header["wrap"], password)
            except (InvalidTag, ValueError, KeyError):
                raise NeedPassword("密碼不正確：請輸入做這份備份當時，最高管理員的登入密碼")
        aes = AESGCM(key)
        dst = Path(dst)
        i, ended = 0, False
        try:
            with open(dst, "wb") as out:
                while True:
                    raw = f.read(4)
                    if not raw:
                        break
                    (n,) = struct.unpack(">I", raw)
                    ct = f.read(n)
                    if ended or len(ct) != n:
                        raise OSError("備份檔不完整")
                    for last in (0, 1):
                        try:
                            out.write(aes.decrypt(base + struct.pack(">I", i), ct, struct.pack(">IB", i, last)))
                            ended = bool(last)
                            break
                        except InvalidTag:
                            if last:
                                raise OSError("備份檔已損毀或被修改過")
                    i += 1
            if not ended:
                raise OSError("備份檔不完整（被截斷）")
        except Exception:
            dst.unlink(missing_ok=True)
            raise
    return dst
