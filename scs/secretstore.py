"""本機機密保護（審查 S1、S2、S4、S5、S6 共用）。

Windows：用 DPAPI（CryptProtectData，綁目前的 Windows 使用者＋這台電腦）保護。把資料庫或備份檔複製到
別台電腦、別的 Windows 帳號都解不開。只用 ctypes 呼叫系統內建的 crypt32.dll，不需要新增套件或重新安裝。

其他系統（開發模式）：退回固定遮罩（只是混淆，is_strong() 回傳 False）。

格式：protect() 回傳文字 "dpapi:<base64>" 或 "xor:<base64>"；unprotect() 解不開時丟出 SecretError。
"""
import base64
import hashlib
import sys

ENTROPY = b"DreamON Class system secretstore v1"   # 舊名稱留著不改：改了就解不開已保護的資料
_MASK = hashlib.sha256(b"DreamON report password v1").digest()      # 與 v0.8 以前的遮罩相同（用來搬移舊資料）


class SecretError(Exception):
    pass


def xor(raw):
    return bytes(b ^ _MASK[i % 32] for i, b in enumerate(raw))


def is_strong():
    return sys.platform == "win32"


# ---------- Windows DPAPI ----------

def _dpapi(data, protect):
    import ctypes
    from ctypes import wintypes

    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def blob(b):
        buf = ctypes.create_string_buffer(b, len(b))
        return BLOB(len(b), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    inp, _keep1 = blob(data)
    ent, _keep2 = blob(ENTROPY)
    out = BLOB()
    UI_FORBIDDEN = 0x1
    if protect:
        ok = crypt32.CryptProtectData(ctypes.byref(inp), "DreamON", ctypes.byref(ent), None, None,
                                      UI_FORBIDDEN, ctypes.byref(out))
    else:
        ok = crypt32.CryptUnprotectData(ctypes.byref(inp), None, ctypes.byref(ent), None, None,
                                        UI_FORBIDDEN, ctypes.byref(out))
    if not ok:
        raise SecretError(f"DPAPI {'加密' if protect else '解密'}失敗（錯誤碼 {ctypes.GetLastError()}）："
                          "可能是在別台電腦或別的 Windows 帳號")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))


def protect(data):
    if is_strong():
        return "dpapi:" + base64.b64encode(_dpapi(bytes(data), True)).decode()
    return "xor:" + base64.b64encode(xor(bytes(data))).decode()


def unprotect(text):
    try:
        kind, b64 = str(text).split(":", 1)
        raw = base64.b64decode(b64)
    except (ValueError, TypeError):
        raise SecretError("格式不正確")
    if kind == "dpapi":
        if not is_strong():
            raise SecretError("這是在 Windows 上保護的資料，這裡解不開")
        return _dpapi(raw, False)
    if kind == "xor":
        return xor(raw)
    raise SecretError(f"不認得的保護方式：{kind}")


def is_protected_text(text):
    return isinstance(text, str) and text.split(":", 1)[0] in ("dpapi", "xor")
