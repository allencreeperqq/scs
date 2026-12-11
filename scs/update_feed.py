"""線上更新資訊：程式自動連上 GitHub 取得最新版本，最高管理員可在「設定 → 程式更新」下載安裝。

・更新放在獨立的公開儲存庫（UPDATE_REPO），和授權／維護狀態清單（dreamon-license 的 GitHub Pages）分開
・每個 Release 附上：
    update.txt                   更新資訊（開發端私鑰簽章，格式和授權檔相同），由 tools/publish_update.py 產生
    DreamON-Update-<版本>.scsupd  程式更新包（本身也有開發端簽章，安裝前會再完整驗證一次）
    DreamON-Setup-<版本>.exe      完整安裝檔（需要新版執行環境時改用它）
・程式只發出 HTTPS GET，不上傳任何門市資料
・開發者停止更新維護（撤銷或到期）後不再檢查、也不能安裝更新

update.txt 的內容（payload）：
  {"type": "update_feed", "version", "published_at", "notes", "min_runtime",
   "package":   {"name", "url", "sha256", "size"},
   "installer": {"name", "url", "sha256"}}
"""
import hashlib
import json

from . import clock
from .db import get_setting, set_setting
from .license import parse_and_verify

UPDATE_REPO = "allencreeperqq/dreamon-updates"
FEED_NAME = "update.txt"
FEED_URL = f"https://github.com/{UPDATE_REPO}/releases/latest/download/{FEED_NAME}"
RELEASES_PAGE = f"https://github.com/{UPDATE_REPO}/releases/latest"
FEED_TYPE = "update_feed"
ALLOWED_PREFIX = f"https://github.com/{UPDATE_REPO}/releases/download/"
MAX_FEED_BYTES = 64 * 1024
MAX_PACKAGE_BYTES = 50 * 1024 * 1024


def _version(v):
    from .updater import parse_version
    return parse_version(v)


def verify_feed(blob, public_key_b64=None):
    """驗證更新資訊的簽章與內容，回傳 payload；不對回傳 None。"""
    p = parse_and_verify(blob, public_key_b64, FEED_TYPE)
    if not p:
        return None
    try:
        _version(p["version"])
        pkg = p["package"]
        if not str(pkg["url"]).startswith(ALLOWED_PREFIX) or len(pkg["sha256"]) != 64 or int(pkg["size"]) <= 0:
            return None
        inst = p.get("installer")
        if inst and not str(inst.get("url", "")).startswith(ALLOWED_PREFIX):
            return None
    except Exception:                    # noqa: BLE001 —— 任何格式問題都當作無效
        return None
    return p


def record_check(conn, blob=None, error=None, now=None, public_key_b64=None):
    """記錄一次檢查結果。blob 是下載到的 update.txt；回傳 (成功與否, 說明)。"""
    now = now or clock.now()
    set_setting(conn, "update_last_attempt", clock.ts(now))
    if error is not None:
        set_setting(conn, "update_last_error", str(error)[:200])
        return False, f"無法取得更新資訊：{error}"
    p = verify_feed(blob, public_key_b64)
    if p is None:
        set_setting(conn, "update_last_error", "更新資訊簽章不符或格式錯誤")
        return False, "更新資訊簽章不符或格式錯誤，已忽略"
    old = verify_feed(get_setting(conn, "update_feed_blob"), public_key_b64)
    if old is None or _version(p["version"]) >= _version(old["version"]):   # 不接受比已知更舊的資訊
        set_setting(conn, "update_feed_blob", blob.strip())
    set_setting(conn, "update_last_success", clock.ts(now))
    set_setting(conn, "update_last_error", "")
    return True, "已取得更新資訊"


def latest(conn, public_key_b64=None):
    return verify_feed(get_setting(conn, "update_feed_blob"), public_key_b64)


def status(conn, current_version, runtime, license_ok, public_key_b64=None):
    """設定頁顯示用。

    state：ended（停止更新維護或授權無效）／unknown（還沒取得資訊）／current（已是最新）／available（可以更新）／
           installer（新版需要完整安裝檔）
    """
    p = latest(conn, public_key_b64)
    out = {"feed": p, "checked_at": get_setting(conn, "update_last_success"),
           "error": get_setting(conn, "update_last_error") or None}
    if not license_ok:
        out["state"] = "ended"
    elif p is None:
        out["state"] = "unknown"
    elif _version(p["version"]) <= _version(current_version):
        out["state"] = "current"
    elif runtime is not None and int(p.get("min_runtime", 1)) > runtime:
        out["state"] = "installer"
    else:
        out["state"] = "available"
    return out


def check_package(data, feed):
    """下載完的更新包要和更新資訊上的大小、SHA-256 一致。"""
    pkg = feed["package"]
    if len(data) != int(pkg["size"]):
        raise ValueError(f"下載的檔案大小不符（{len(data)} / {pkg['size']}），請重新下載")
    if hashlib.sha256(data).hexdigest() != pkg["sha256"].lower():
        raise ValueError("下載的檔案內容和更新資訊不符，請重新下載")


def make_feed(version, notes, min_runtime, package_path, installer_name=None, installer_sha256=None,
              repo=UPDATE_REPO, now=None):
    """開發端：產生更新資訊 payload（再用 tools/license_tool.sign 簽章）。"""
    from pathlib import Path
    pkg = Path(package_path)
    data = pkg.read_bytes()
    base = f"https://github.com/{repo}/releases/download/v{version}/"
    p = {"type": FEED_TYPE, "version": version, "published_at": clock.ts(now or clock.now()), "notes": notes,
         "min_runtime": int(min_runtime),
         "package": {"name": pkg.name, "url": base + pkg.name, "sha256": hashlib.sha256(data).hexdigest(),
                     "size": len(data)}}
    if installer_name:
        p["installer"] = {"name": installer_name, "url": base + installer_name, "sha256": installer_sha256 or ""}
    return json.loads(json.dumps(p))
