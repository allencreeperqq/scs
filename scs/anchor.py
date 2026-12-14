"""資料庫以外的錨點（審查 S5、S6）。

・稽核錨點：記下「稽核紀錄筆數＋最後一筆 hash」。有人刪掉最後幾筆紀錄（截尾），hash chain 本身仍然合法，
  但筆數會比錨點少、或第 N 筆的 hash 對不上 → 開程式時紅色警示並寫一筆稽核紀錄（進月報）。
・版本下限：記下這台電腦用過的最新程式版本。程式碼被換回較舊的（含已知問題的）簽章版本 → 警示並記錄。
  最高管理員／任何人在設定頁「回復到安裝時的版本」是正常操作，會先清除下限。

存放位置：Windows＝登錄檔 HKCU\\Software\\DreamON\\Anchors（值用 scs.secretstore 保護）；
其他系統（開發）＝資料夾裡的 anchors.json。記憶體資料庫（測試）不使用稽核錨點。
還原備份是合法的「倒退」：還原後重新記錄錨點，並把還原前的錨點寫進 backup.restore 稽核紀錄。
"""
import hashlib
import json
import sys
from pathlib import Path

from . import audit, clock, secretstore

REG_PATH = r"Software\DreamON\Anchors"   # 舊名稱留著不改：改了會讀不到既有的時間錨點
STORE_FILE = None            # 非 Windows：anchors.json 的位置（None = ~/.local/share/scs/anchors.json；測試可改）
TAIL_VERIFY = 5000


def _file():
    return Path(STORE_FILE) if STORE_FILE else Path.home() / ".local" / "share" / "scs" / "anchors.json"


def _read(name):
    try:
        if sys.platform == "win32" and STORE_FILE is None:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_PATH) as k:
                text = winreg.QueryValueEx(k, name)[0]
        else:
            text = json.loads(_file().read_text(encoding="utf-8")).get(name)
        if not text:
            return None
        return json.loads(secretstore.unprotect(text).decode("utf-8"))
    except (OSError, ValueError, secretstore.SecretError):
        return None


def _write(name, value):
    try:
        text = secretstore.protect(json.dumps(value).encode("utf-8")) if value is not None else None
        if sys.platform == "win32" and STORE_FILE is None:
            import winreg
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, REG_PATH) as k:
                if text is None:
                    try:
                        winreg.DeleteValue(k, name)
                    except OSError:
                        pass
                else:
                    winreg.SetValueEx(k, name, 0, winreg.REG_SZ, text)
            return
        f = _file()
        data = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        if text is None:
            data.pop(name, None)
        else:
            data[name] = text
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(data), encoding="utf-8")
    except (OSError, ValueError, secretstore.SecretError):
        pass                 # 錨點寫不進去不能影響使用


# ---------- 稽核錨點 ----------

def _db_name(conn):
    for row in conn.execute("PRAGMA database_list"):
        if row[1] == "main" and row[2]:
            return "audit:" + hashlib.sha256(str(Path(row[2]).resolve()).lower().encode()).hexdigest()[:16]
    return None


def current(conn):
    n, _ = audit.fingerprint(conn)
    row = conn.execute("SELECT hash FROM audit_logs ORDER BY id DESC LIMIT 1").fetchone()
    return {"count": n, "hash": row[0] if row else audit.GENESIS}


def saved(conn):
    name = _db_name(conn)
    return _read(name) if name else None


_last_saved = {}          # v1.1.4：這次執行已經寫過的錨點內容；沒變就不再寫（Windows 上每次寫都是登錄檔＋DPAPI）


def save(conn):
    name = _db_name(conn)
    if name:
        cur = current(conn)
        key = (cur["count"], cur["hash"])
        name_key = (name, STORE_FILE)
        if _last_saved.get(name_key) == key and _read(name) is not None:
            return
        cur["at"] = clock.ts(clock.now())
        _write(name, cur)
        _last_saved[name_key] = key


def problems(conn):
    """回傳發現的問題（文字清單）；沒問題回傳 []。"""
    out = []
    bad = audit.verify_chain(conn, last=TAIL_VERIFY)
    if bad is not None:
        out.append(f"稽核紀錄第 {bad} 筆之後被改過（雜湊鏈不符）")
    a = saved(conn)
    if a:
        n = conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0]
        if n < a["count"]:
            out.append(f"稽核紀錄比上次少了 {a['count'] - n} 筆（上次 {a['count']} 筆，現在 {n} 筆），可能被刪除")
        else:
            row = conn.execute("SELECT hash FROM audit_logs ORDER BY id LIMIT 1 OFFSET ?",
                               (a["count"] - 1,)).fetchone() if a["count"] else None
            if a["count"] and (row is None or row[0] != a["hash"]):
                out.append(f"稽核紀錄第 {a['count']} 筆和上次記下的不同，之前的紀錄可能被刪改")
    return out


def startup_check(conn, now=None):
    """開程式時呼叫：有問題就寫一筆稽核紀錄（進月報）並回傳警示文字；最後更新錨點。"""
    from .db import transaction
    found = problems(conn)
    if found:
        with transaction(conn):
            audit.log(conn, None, "audit.anchor_mismatch", after={"problems": found},
                      summary="⚠ 稽核紀錄可能被刪改：" + "；".join(found), now=now)
    save(conn)
    return found


# ---------- 程式版本下限 ----------

def _vt(v):
    try:
        return tuple(int(x) for x in str(v).split("."))
    except ValueError:
        return (0,)


def check_version(version, source="bundled"):
    """回傳警示文字（程式比這台電腦用過的版本舊）或 None；之後把下限更新為目前版本。開發模式不檢查。"""
    if source == "dev":
        return None
    floor = _read("version_floor")
    msg = None
    if floor and _vt(version) < _vt(floor.get("version")):
        msg = (f"目前執行的程式版本 {version} 比這台電腦曾經使用過的 {floor['version']} 舊："
               "程式資料夾可能被換過。若不是有人在設定頁按「回復到安裝時的版本」或重新安裝舊版，請聯絡開發者")
    if not floor or _vt(version) != _vt(floor.get("version")):
        _write("version_floor", {"version": version, "at": clock.ts(clock.now())})
    return msg


def clear_version_floor():
    """正常的「回復到安裝時的版本」前呼叫。"""
    _write("version_floor", None)
