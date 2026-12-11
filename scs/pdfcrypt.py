"""PDF 加密（AES-256，PDF 標準安全處理程式 V5 / R6）。

Qt 的 QPdfWriter 不能加密，所以先由 Qt 產生一般 PDF，再用這裡把整份檔案改寫成加密版：
・所有字串、所有資料流（內容、字型、XMP 中繼資料）都用 AES-256-CBC 加密
・開啟時需要輸入密碼（使用者密碼）；Adobe Reader、Edge、Chrome、Firefox、手機都能開
・只用到執行環境本來就有的 cryptography 與 hashlib，不需要新增套件

只處理「傳統 xref 表」格式的 PDF（Qt 產生的就是這種）；遇到不認得的格式會丟出 ValueError，不會產生壞檔。
"""
import hashlib
import os
import re
import unicodedata

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

PERMISSIONS = -4            # 開啟後可列印、複製（只限制「打不開」，不限制操作）
MIN_PASSWORD_LEN = 4


# ---------- 加密演算法（ISO 32000-2 §7.6.4.3） ----------

def _aes_cbc(key, iv, data):
    enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    return enc.update(data) + enc.finalize()


def _aes_ecb(key, data):
    enc = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return enc.update(data) + enc.finalize()


def _hash_r6(password, salt, udata=b""):
    """Algorithm 2.B"""
    k = hashlib.sha256(password + salt + udata).digest()
    i = 0
    while True:
        i += 1
        e = _aes_cbc(k[:16], k[16:32], (password + k + udata) * 64)
        k = (hashlib.sha256, hashlib.sha384, hashlib.sha512)[sum(e[:16]) % 3](e).digest()
        if i >= 64 and e[-1] <= i - 32:
            return k[:32]


def _pw(password):
    """PDF 2.0 規定密碼先做 SASLprep 再轉 UTF-8、取前 127 位元組；這裡用 NFKC 正規化（一般密碼結果相同）。"""
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LEN:
        raise ValueError(f"PDF 密碼至少 {MIN_PASSWORD_LEN} 個字")
    return unicodedata.normalize("NFKC", password).encode("utf-8")[:127]


def _security(user_pw, owner_pw, file_key, permissions=PERMISSIONS):
    """回傳加密字典需要的 U、UE、O、OE、Perms。"""
    u_vs, u_ks, o_vs, o_ks = (os.urandom(8) for _ in range(4))
    U = _hash_r6(user_pw, u_vs) + u_vs + u_ks
    UE = _aes_cbc(_hash_r6(user_pw, u_ks), b"\0" * 16, file_key)
    O = _hash_r6(owner_pw, o_vs, U) + o_vs + o_ks
    OE = _aes_cbc(_hash_r6(owner_pw, o_ks, U), b"\0" * 16, file_key)
    perms = (permissions & 0xFFFFFFFF).to_bytes(4, "little") + b"\xff\xff\xff\xff" + b"Tadb" + os.urandom(4)
    return U, UE, O, OE, _aes_ecb(file_key, perms)


KEY_FIELDS = ("file_key", "U", "UE", "O", "OE", "Perms")


def make_keys(user_password, owner_password=None):
    """產生一組加密金鑰（檔案金鑰＋加密字典的 U、UE、O、OE、Perms）。

    存起來之後，不必知道密碼也能用同一組金鑰加密新的 PDF（每個字串、資料流都用新的隨機 IV），
    打開時仍要輸入當初的密碼。報表用它來以「最高管理員的登入密碼」加密：只在知道密碼的時候
    （建立帳號、登入、改密碼）產生金鑰，資料庫裡不必存密碼本身。
    """
    upw = _pw(user_password)
    opw = _pw(owner_password) if owner_password else upw
    file_key = os.urandom(32)
    return dict(zip(KEY_FIELDS, (file_key,) + _security(upw, opw, file_key)))


def keys_match(keys, password):
    """這組金鑰是不是用這個密碼產生的。"""
    try:
        U = keys["U"]
        return _hash_r6(_pw(password), U[32:40]) == U[:32]
    except (KeyError, ValueError, TypeError):
        return False


def check_password(data, password):
    """驗證密碼能不能打開這份加密 PDF（給測試與「核對」用）。"""
    m = re.search(rb"/U\s*<([0-9a-fA-F]+)>", data)
    if not m:
        return False
    return keys_match({"U": bytes.fromhex(m.group(1).decode())}, password)


def is_encrypted(data):
    return re.search(rb"trailer\s*<<[^>]*?/Encrypt\s+\d+\s+\d+\s+R", data, re.S) is not None or \
        b"/Filter /Standard" in data


class _Enc:
    def __init__(self, key):
        self.key = key

    def __call__(self, raw):
        iv = os.urandom(16)
        pad = 16 - len(raw) % 16
        return iv + _aes_cbc(self.key, iv, raw + bytes([pad]) * pad)


# ---------- PDF 改寫 ----------

_WS = b" \t\r\n\f\0"
_DELIM = b"()<>[]{}/%"
_ESC = {ord("n"): b"\n", ord("r"): b"\r", ord("t"): b"\t", ord("b"): b"\b", ord("f"): b"\f",
        ord("("): b"(", ord(")"): b")", ord("\\"): b"\\"}


def _literal(data, i):
    """data[i] == '('；回傳 (原始位元組, 結束後的位置)。"""
    out, depth, i = bytearray(), 1, i + 1
    while i < len(data):
        c = data[i]
        if c == 0x5C:                                   # 反斜線
            n = data[i + 1]
            if n in _ESC:
                out += _ESC[n]
                i += 2
            elif 0x30 <= n <= 0x37:                     # \ddd 八進位
                j = i + 1
                while j < len(data) and j < i + 4 and 0x30 <= data[j] <= 0x37:
                    j += 1
                out.append(int(data[i + 1:j], 8) & 0xFF)
                i = j
            elif n in (0x0D, 0x0A):                     # 換行接續
                i += 2
                if n == 0x0D and i < len(data) and data[i] == 0x0A:
                    i += 1
            else:
                out.append(n)
                i += 2
            continue
        if c == 0x28:
            depth += 1
        elif c == 0x29:
            depth -= 1
            if depth == 0:
                return bytes(out), i + 1
        out.append(c)
        i += 1
    raise ValueError("PDF 字串沒有結束")


def _transform(body, enc):
    """把物件內容（不含資料流）裡的字串全部加密成十六進位字串。回傳 (新內容, 'stream' 關鍵字位置或 None)。"""
    out, i, n = bytearray(), 0, len(body)
    while i < n:
        c = body[i]
        if c == 0x28:                                   # (literal)
            raw, i = _literal(body, i)
            out += b"<" + enc(raw).hex().encode() + b">"
        elif c == 0x3C and i + 1 < n and body[i + 1] == 0x3C:
            out += b"<<"
            i += 2
        elif c == 0x3C:                                 # <hex>
            j = body.index(b">", i)
            h = re.sub(rb"\s", b"", body[i + 1:j])
            if len(h) % 2:
                h += b"0"
            out += b"<" + enc(bytes.fromhex(h.decode())).hex().encode() + b">"
            i = j + 1
        elif c == 0x25:                                 # 註解
            j = i
            while j < n and body[j] not in b"\r\n":
                j += 1
            i = j
        elif body.startswith(b"stream", i) and (i == 0 or body[i - 1] in _WS + b">") \
                and (i + 6 < n and body[i + 6] in b"\r\n"):
            return bytes(out), i
        else:
            out.append(c)
            i += 1
    return bytes(out), None


def _xref(data):
    m = re.search(rb"startxref\s+(\d+)\s+%%EOF\s*$", data)
    if not m:
        raise ValueError("找不到 startxref")
    pos = int(m.group(1))
    if not data.startswith(b"xref", pos):
        raise ValueError("不支援 xref stream 格式的 PDF")
    tpos = data.index(b"trailer", pos)
    offsets = {}
    lines = data[pos + 4:tpos].split()
    k = 0
    while k < len(lines):
        start, count = int(lines[k]), int(lines[k + 1])
        k += 2
        for j in range(count):
            off, gen, kind = lines[k], lines[k + 1], lines[k + 2]
            k += 3
            if kind == b"n":
                offsets[start + j] = (int(off), int(gen))
    end = data.index(b"startxref", tpos)
    return offsets, data[tpos + 7:end]


def _obj_body(data, off):
    m = re.compile(rb"(\d+)\s+(\d+)\s+obj").match(data, off)
    if not m:
        raise ValueError(f"位置 {off} 不是物件開頭")
    return m.end()


def _int_obj(data, offsets, num):
    off, _ = offsets[num]
    s = _obj_body(data, off)
    m = re.compile(rb"\s*(\d+)\s*endobj").match(data, s)
    if not m:
        raise ValueError(f"物件 {num} 不是整數")
    return int(m.group(1))


def encrypt_pdf(data, user_password=None, owner_password=None, keys=None):
    """回傳加密後的 PDF 位元組。給密碼（owner_password 預設與 user_password 相同），或給 make_keys() 的金鑰。"""
    if keys is None:
        keys = make_keys(user_password, owner_password)
    if any(not isinstance(keys.get(k), bytes) for k in KEY_FIELDS) or len(keys["file_key"]) != 32:
        raise ValueError("PDF 加密金鑰不完整")
    if not data.startswith(b"%PDF-"):
        raise ValueError("不是 PDF 檔")
    if is_encrypted(data):
        raise ValueError("這個 PDF 已經加密過了")
    offsets, trailer = _xref(data)

    enc = _Enc(keys["file_key"])
    out = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    new_off = {}
    for num in sorted(offsets):
        off, gen = offsets[num]
        s = _obj_body(data, off)
        e = data.index(b"endobj", s)
        # 資料流內容可能剛好含有 endobj 字樣：先找 stream，用 /Length 取得確切長度
        body, sp = _transform(data[s:e], enc)
        if sp is None:
            new_off[num] = len(out)
            out += f"{num} {gen} obj".encode() + body.rstrip() + b"\nendobj\n"
            continue
        dict_txt = body
        m = re.search(rb"/Length\s+(\d+)(?:\s+(\d+)\s+R)?", dict_txt)
        if not m:
            raise ValueError(f"物件 {num} 的資料流沒有長度")
        length = _int_obj(data, offsets, int(m.group(1))) if m.group(2) is not None else int(m.group(1))
        ds = s + sp + 6
        if data[ds:ds + 2] == b"\r\n":
            ds += 2
        else:
            ds += 1
        raw = data[ds:ds + length]
        if len(raw) != length:
            raise ValueError(f"物件 {num} 的資料流長度不符")
        cipher = enc(raw)
        dict_txt = dict_txt[:m.start()] + f"/Length {len(cipher)}".encode() + dict_txt[m.end():]
        new_off[num] = len(out)
        out += f"{num} {gen} obj".encode() + dict_txt.rstrip() + b"\nstream\n" + cipher + b"\nendstream\nendobj\n"

    # 加密字典（本身的字串不加密）
    U, UE, O, OE, perms = (keys[k] for k in KEY_FIELDS[1:])
    enc_num = max(offsets) + 1
    new_off[enc_num] = len(out)
    out += (f"{enc_num} 0 obj\n<< /Filter /Standard /V 5 /R 6 /Length 256 "
            f"/CF << /StdCF << /AuthEvent /DocOpen /CFM /AESV3 /Length 32 >> >> /StmF /StdCF /StrF /StdCF "
            f"/O <{O.hex()}> /U <{U.hex()}> /OE <{OE.hex()}> /UE <{UE.hex()}> /P {PERMISSIONS} "
            f"/Perms <{perms.hex()}> /EncryptMetadata true >>\nendobj\n").encode()

    size = enc_num + 1
    xref_pos = len(out)
    out += f"xref\n0 {size}\n".encode()
    for k in range(size):
        if k in new_off:
            out += f"{new_off[k]:010d} {offsets.get(k, (0, 0))[1]:05d} n \n".encode()
        else:
            out += b"0000000000 65535 f \n"
    root = re.search(rb"/Root\s+(\d+\s+\d+\s+R)", trailer)
    info = re.search(rb"/Info\s+(\d+\s+\d+\s+R)", trailer)
    ids = re.search(rb"/ID\s*\[\s*<([0-9a-fA-F]*)>", trailer)
    if not root:
        raise ValueError("PDF 沒有 Root")
    fid = ids.group(1).decode() if ids else os.urandom(16).hex()
    out += (f"trailer\n<< /Size {size} /Root {root.group(1).decode()} "
            + (f"/Info {info.group(1).decode()} " if info else "")
            + f"/ID [<{fid}> <{fid}>] /Encrypt {enc_num} 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n").encode()
    return bytes(out)

