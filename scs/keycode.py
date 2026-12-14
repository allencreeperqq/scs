"""授權金鑰與開發者備援金鑰（v1.1.0；v1.1.1 起授權金鑰改綁「門市名稱」）。

開發者用授權工具輸入「門市名稱」產生一串授權金鑰，門市輸入同樣的門市名稱＋金鑰即可，不必傳檔案、也不必連網。

金鑰 = 「資料＋Ed25519 簽章」用 32 個英數字（去掉容易看錯的 I、O、0、1）寫出來，每 5 個字一組。
簽章的內容包含門市名稱（或機器碼），名稱對不上金鑰就無效；簽章要用開發者的私鑰才做得出來，
原始碼公開也偽造不了（程式裡只有公鑰）。

・門市授權金鑰（種類 3，v1.1.1 起）：資料 = 授權序號（4 bytes），簽章綁門市名稱。永久有效、不綁電腦，
  換電腦或重灌後輸入同樣的門市名稱＋金鑰即可；門市名稱會顯示在視窗標題與報表上。
・授權金鑰（種類 1，v1.1.0）：資料 = 授權序號，簽章綁機器碼。v1.1.3 起停用（只用來辨認、提示改用門市金鑰）。
・備援金鑰（種類 2）：資料 = 到期時間（4 bytes，2020-01-01 起算的分鐘數）＋一次性編號（4 bytes）。
  在登入畫面用開發者備援帳號登入、修改帳號與密碼用；有效期限內只能用一次。
"""
import base64
import unicodedata
from datetime import datetime, timedelta

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
GROUP = 5
SIG_LEN = 64
LICENSE, SUPPORT, STORE = 1, 2, 3
DATA_LEN = {LICENSE: 4, SUPPORT: 8, STORE: 4}
DOMAIN = {LICENSE: b"SCS-LICENSE-KEY-v1|", SUPPORT: b"SCS-SUPPORT-KEY-v1|", STORE: b"SCS-STORE-KEY-v1|"}
LICENSE_KINDS = (LICENSE, STORE)
EPOCH = datetime(2020, 1, 1)


class KeyFormatError(ValueError):
    """金鑰格式不對（打錯字、少貼了幾個字）。"""


def _to_text(raw):
    n, bits, out = 0, 0, []
    for b in raw:
        n = (n << 8) | b
        bits += 8
        while bits >= 5:
            bits -= 5
            out.append(ALPHABET[(n >> bits) & 31])
    if bits:
        out.append(ALPHABET[(n << (5 - bits)) & 31])
    s = "".join(out)
    return "-".join(s[i:i + GROUP] for i in range(0, len(s), GROUP))


def _from_text(text):
    s = "".join(ch for ch in (text or "").upper() if not ch.isspace() and ch != "-")
    if not s or any(ch not in ALPHABET for ch in s):
        raise KeyFormatError("金鑰裡有不正確的字元（只會有英文字母與數字 2～9），請直接複製貼上")
    n, bits, out = 0, 0, bytearray()
    for ch in s:
        n = (n << 5) | ALPHABET.index(ch)
        bits += 5
        if bits >= 8:
            bits -= 8
            out.append((n >> bits) & 0xFF)
    return bytes(out)


def _message(kind, machine, data):
    return DOMAIN[kind] + machine.encode("utf-8") + b"|" + data


def make(private_key, kind, machine, data):
    """開發端：產生金鑰文字。"""
    if len(data) != DATA_LEN[kind]:
        raise ValueError("資料長度不對")
    return _to_text(bytes([kind]) + data + private_key.sign(_message(kind, machine, data)))


def parse(text):
    """拆出 (種類, 資料, 簽章)；格式不對丟 KeyFormatError。"""
    raw = _from_text(text)
    if not raw or raw[0] not in DATA_LEN:
        raise KeyFormatError("這不是本系統的金鑰，請確認有沒有貼錯")
    kind = raw[0]
    need = 1 + DATA_LEN[kind] + SIG_LEN
    if len(raw) != need:
        raise KeyFormatError("金鑰長度不對（可能少貼或多貼了幾個字），請整串重新複製貼上")
    return kind, raw[1:1 + DATA_LEN[kind]], raw[1 + DATA_LEN[kind]:]


def verify(public_key_b64, text, kind, machine):
    """檢查金鑰是不是開發者發給這台電腦的。回傳資料 bytes；簽章不符回傳 None；格式不對丟 KeyFormatError。"""
    k, data, sig = parse(text)
    if k != kind:
        if kind in LICENSE_KINDS and k in LICENSE_KINDS:
            return None                  # 兩種授權金鑰互相不通：當成「對不上」
        raise KeyFormatError("這是「開發者備援金鑰」，不是授權金鑰" if k == SUPPORT
                             else "這是「授權金鑰」，不是開發者備援金鑰")
    if not public_key_b64:
        return None
    try:
        Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key_b64)).verify(sig, _message(kind, machine, data))
    except InvalidSignature:
        return None
    return data


def normalize(text):
    """存進資料庫的標準寫法（大寫、每 5 字一組）。"""
    k, data, sig = parse(text)
    return _to_text(bytes([k]) + data + sig)


# ---------- 授權金鑰 ----------

def kind_of(text):
    return parse(text)[0]


def store_display(name):
    """門市名稱的顯示寫法：全形英數轉半形、去頭尾空白、連續空白只留一個。"""
    return " ".join(unicodedata.normalize("NFKC", name or "").split())


def store_binding(name):
    """簽章用的門市名稱：顯示寫法再不分大小寫（避免門市打字差一點點就對不上）。"""
    return store_display(name).casefold()


def license_data(serial):
    return int(serial).to_bytes(4, "big")


def license_id(data):
    return f"K-{int.from_bytes(data, 'big'):06d}"


# ---------- 備援金鑰 ----------

def support_data(expires_at, nonce):
    minutes = int((expires_at - EPOCH).total_seconds() // 60)
    return minutes.to_bytes(4, "big") + nonce


def support_fields(data):
    """回傳 (到期時間, 一次性編號 hex)。"""
    return EPOCH + timedelta(minutes=int.from_bytes(data[:4], "big")), data[4:].hex()
