"""授權驗證與維護狀態（需求 7；v1.1.0 改為「授權金鑰」）。

v1.1.1 起：開發者用授權工具輸入「門市名稱」，產生一串綁定該名稱的「授權金鑰」（scs/keycode.py）。
第一次設定（建立最高管理員）或「系統管理 → 授權」輸入門市名稱＋金鑰即可啟用：永久有效、不綁電腦，
換電腦或重灌後輸入同樣的名稱＋金鑰就好。門市名稱顯示在視窗標題、登入畫面與報表上。
v1.1.0 綁機器碼的授權金鑰仍然有效。也不再從網路自動取得授權。

維護狀態清單（程式內部稱撤銷清單，開發端放在 GitHub Pages，門市程式每天「只下載」一次，不上傳任何資料）：
  {"type": "revocation_list", "issued_at": "YYYY-MM-DD HH:MM:SS", "revoked": [授權編號, ...], "all_ended": bool}
開發者把某個授權編號放進清單，或把 all_ended 設為 true（全部停止更新維護），門市下載到後顯示
「開發者已經停止更新維護該系統」：所有功能照常使用，只是不能再更新程式（設定頁的程式更新也會顯示紅字）。

舊版（v1.0.x 以前）的簽章授權檔仍然有效，已啟用的門市升級後不必重新授權。
簽章檔格式：<base64url(payload JSON)>.<base64url(Ed25519 簽章)>，以開發端私鑰簽發。

・沒有授權／金鑰不符／不是這台電腦的授權／系統時間被調回 → 唯讀模式（仍可登入、檢視、匯出報表）
・連不上網路不會影響使用
"""
import base64
import hashlib
import json
import platform
import sys
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from . import audit, clock, keycode
from .auth import require
from .config import CLOCK_ROLLBACK_TOLERANCE_MINUTES
from .db import get_setting, set_setting, transaction
from .errors import ValidationError
from .license_key import PUBLIC_KEY_B64

VALID, MISSING, INVALID, EXPIRED, WRONG_MACHINE, CLOCK_ROLLBACK, REVOKED, OFFLINE = (
    "valid", "missing", "invalid", "expired", "wrong_machine", "clock_rollback", "revoked", "offline_too_long")

EXPIRY_WARNING_DAYS = 30           # 到期前 30 天開始提醒
CRL_CLOCK_SLACK = timedelta(days=1)  # 撤銷清單時間比本機晚超過 1 天 → 視為本機時間被調回

MESSAGES = {
    VALID: "授權有效",
    MISSING: ("尚未輸入授權金鑰，系統為唯讀模式：請最高管理員到「系統管理 → 授權」"
              "輸入開發者給的門市名稱與授權金鑰"),
    INVALID: "授權資料簽章不符或已損毀，系統為唯讀模式：請最高管理員重新輸入授權金鑰",
    EXPIRED: "開發者已經停止更新維護該系統（維護期限已到），本軟體仍可正常使用，但不再提供程式更新",
    WRONG_MACHINE: ("授權金鑰與門市名稱或這台電腦對不上，系統為唯讀模式："
                    "請最高管理員到「系統管理 → 授權」重新輸入開發者給的門市名稱與授權金鑰"),
    CLOCK_ROLLBACK: ("偵測到電腦時間被調回，系統為唯讀模式。請先把電腦時間校正為正確時間；"
                     "校正後仍未恢復，請管理員以上到「首頁 → 系統狀態」按「電腦時間已校正，解除鎖定」"),
    REVOKED: "開發者已經停止更新維護該系統，本軟體仍可正常使用，但不再提供程式更新",
    OFFLINE: "（已停用）",
}
ENDED_STATES = (REVOKED, EXPIRED)                 # 停止更新維護：仍可使用全部功能
USABLE_STATES = (VALID,) + ENDED_STATES
ENDED_NOTICE = "開發者已經停止更新維護該系統"
ENDED_MESSAGE = "開發者已經停止更新維護該系統，本軟體仍可正常使用"     # 與契約第四條第四項第一款一致
ENDED_FOOTER = ENDED_NOTICE


@dataclass(frozen=True)
class LicenseStatus:
    state: str
    payload: dict | None = None

    @property
    def ok(self):
        """授權有效而且還在維護期內（可以更新程式）。"""
        return self.state == VALID

    @property
    def usable(self):
        """可以正常使用（寫入資料）：授權有效，或已停止更新維護。"""
        return self.state in USABLE_STATES

    @property
    def ended(self):
        """開發者已經停止更新維護該系統（撤銷或到期）：仍可使用全部功能，但不再更新。"""
        return self.state in ENDED_STATES

    @property
    def expiry_text(self):
        if not self.payload:
            return "—"
        return self.payload.get("expires_on") or "永久授權"

    def days_left(self, today):
        if not self.payload or not self.payload.get("expires_on"):
            return None
        return (clock.parse_date(self.payload["expires_on"]) - today).days

    def expiring_soon(self, today):
        d = self.days_left(today)
        return self.ok and d is not None and d <= EXPIRY_WARNING_DAYS

    @property
    def message(self):
        msg = MESSAGES[self.state]
        if self.ok and self.payload:
            msg += f"（到期日：{self.expiry_text}）"
        return msg

    def warning(self, today):
        """到期前提醒文字；不需提醒回傳 None。"""
        if self.expiring_soon(today):
            return (f"授權將於 {self.payload['expires_on']} 到期（剩 {self.days_left(today)} 天）。"
                    "到期後仍可使用，但不再提供程式更新；要續約請聯絡開發端")
        return None


def _b64d(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _raw_machine_id():
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography",
                                0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k:
                return winreg.QueryValueEx(k, "MachineGuid")[0]
        except OSError:
            pass
        return "unknown"            # 讀不到 MachineGuid：不要退回電腦名稱（任何人都能改成一樣）
    for p in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
        try:
            return Path(p).read_text(encoding="ascii").strip()
        except OSError:
            continue
    return platform.node()


def machine_hash(mid):
    """v1.0.1～v1.0.2 雲端授權用（已停用，只為了讓當時取得的授權繼續有效）：機器碼的雜湊。

    寫成 "h:<雜湊>"：舊版程式（v1.0.0 以前）會把它當成「另一台電腦的機器碼」而拒絕，不會誤當成不綁電腦的授權。
    """
    return "h:" + hashlib.sha256(("scs-mh:" + mid).encode()).hexdigest()[:32]


def machine_matches(machine, mine):
    return machine == "*" or machine == mine or machine == machine_hash(mine)


def machine_id():
    """本機機器碼（Windows 取登錄檔 MachineGuid，Linux 取 /etc/machine-id），雜湊後取前 16 碼。"""
    return hashlib.sha256(("scs:" + _raw_machine_id()).encode()).hexdigest()[:16]


def _public_key(b64=None):
    key = b64 if b64 is not None else PUBLIC_KEY_B64
    if not key:
        return None
    return Ed25519PublicKey.from_public_bytes(base64.b64decode(key))


def parse_and_verify(blob, public_key_b64=None, expected_type="license"):
    """驗證簽章與檔案種類並回傳 payload；失敗回傳 None。"""
    pub = _public_key(public_key_b64)
    if pub is None or not blob or blob.strip().count(".") != 1:
        return None
    body, sig = blob.strip().split(".")
    try:
        pub.verify(_b64d(sig), body.encode())
        payload = json.loads(_b64d(body))
    except (InvalidSignature, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("type", "license") != expected_type:   # 防止把撤銷清單當授權檔（或反之）
        return None
    return payload


def _revoked_ids(conn, public_key_b64=None):
    crl = parse_and_verify(get_setting(conn, "crl_blob"), public_key_b64, "revocation_list")
    return set(crl.get("revoked", [])) if crl else set()


def _ended(conn, license_id, public_key_b64=None):
    """開發者是否已停止更新維護：這個授權編號在清單上，或清單標示「全部停止更新維護」。"""
    crl = parse_and_verify(get_setting(conn, "crl_blob"), public_key_b64, "revocation_list")
    return bool(crl) and (bool(crl.get("all_ended")) or license_id in crl.get("revoked", []))


def _latest_seen(conn):
    """系統見過的最晚時間：clock_last_seen 設定與稽核紀錄最後一筆的時間取較晚者。

    稽核紀錄只能新增、而且有 hash chain，刪掉 clock_last_seen 設定也騙不過時間倒退檢查。
    """
    seen = get_setting(conn, "clock_last_seen")
    row = conn.execute("SELECT ts FROM audit_logs WHERE id > ? ORDER BY id DESC LIMIT 1",
                       (_clock_ack_id(conn),)).fetchone()
    cands = [clock.parse_ts(x) for x in (seen, row[0] if row else None) if x]
    return max(cands) if cands else None


def _clock_ack_id(conn):
    """解除時間鎖定時記下的稽核紀錄編號：在這之前的紀錄（可能帶著錯誤的未來時間）不再用來判斷。"""
    try:
        return int(json.loads(get_setting(conn, "clock_unlock") or "{}").get("audit_id", 0))
    except (ValueError, TypeError, AttributeError):
        return 0


def unlock_clock(conn, session, login_password, now=None, public_key_b64=None):
    """契約第四條第七項：電腦時間校正後，管理員以上自行解除「時間被調回」的唯讀鎖定（留下稽核紀錄）。

    例如電腦曾經被設成未來的日期又改回來，系統會以為時間倒退；確認現在的時間正確後按解除即可。
    不能早於開發者維護狀態清單的簽發時間（那是可信的時間）。
    """
    from .auth import reauthenticate
    now = now or clock.now()
    require(session, "unlock")
    reauthenticate(conn, session, login_password)
    if check(conn, now, public_key_b64).state != CLOCK_ROLLBACK:
        raise ValidationError("目前沒有「時間被調回」的鎖定，不需要解除")
    crl = parse_and_verify(get_setting(conn, "crl_blob"), public_key_b64, "revocation_list")
    if crl and now < clock.parse_ts(crl["issued_at"]) - CRL_CLOCK_SLACK:
        raise ValidationError(f"電腦時間仍然不正確（比開發者在 {crl['issued_at'][:10]} 發布的維護狀態清單還早），"
                              "請先把電腦的日期與時間校正正確")
    before = _latest_seen(conn)
    last_id = conn.execute("SELECT COALESCE(MAX(id), 0) FROM audit_logs").fetchone()[0]
    with transaction(conn):
        set_setting(conn, "clock_unlock", json.dumps({"audit_id": last_id, "at": clock.ts(now)}))
        set_setting(conn, "clock_last_seen", clock.ts(now))
        audit.log(conn, session.user_id, "license.clock_unlock",
                  before={"latest_seen": clock.ts(before) if before else None}, after={"now": clock.ts(now)},
                  summary=f"{session.display_name} 確認電腦時間正確，解除時間倒退鎖定"
                          f"（系統原本記錄的最晚時間：{clock.ts(before)[:16] if before else '—'}）", now=now)


def check(conn, now=None, public_key_b64=None, this_machine=None, url=None):   # url：舊參數，已不使用
    now = now or clock.now()
    last_seen = _latest_seen(conn)
    if last_seen and now < last_seen - timedelta(minutes=CLOCK_ROLLBACK_TOLERANCE_MINUTES):
        return LicenseStatus(CLOCK_ROLLBACK)
    if not last_seen or now > last_seen:
        set_setting(conn, "clock_last_seen", clock.ts(now))

    key = get_setting(conn, "license_key")
    if key:
        return _check_key(conn, key, public_key_b64, this_machine)
    blob = get_setting(conn, "license_blob")          # 舊版授權檔（v1.0.x 以前）
    if not blob:
        return LicenseStatus(MISSING)
    payload = parse_and_verify(blob, public_key_b64)
    if payload is None:
        return LicenseStatus(INVALID)
    if payload.get("license_id") and _ended(conn, payload["license_id"], public_key_b64):
        return LicenseStatus(REVOKED, payload)
    machine = payload.get("machine", "*")
    mine = this_machine or machine_id()
    if machine != "*" and (not machine_matches(machine, mine) or _raw_machine_id() == "unknown" and this_machine is None):
        return LicenseStatus(WRONG_MACHINE, payload)
    if payload.get("expires_on") and now.date() > clock.parse_date(payload["expires_on"]):
        return LicenseStatus(EXPIRED, payload)
    return LicenseStatus(VALID, payload)


def _pub(public_key_b64):
    return public_key_b64 if public_key_b64 is not None else PUBLIC_KEY_B64


def _check_key(conn, key, public_key_b64=None, this_machine=None):
    try:
        kind = keycode.kind_of(key)
        if kind == keycode.STORE:
            name = get_setting(conn, "store_name") or ""
            data = keycode.verify(_pub(public_key_b64), key, keycode.STORE, keycode.store_binding(name))
        else:
            data = keycode.verify(_pub(public_key_b64), key, keycode.LICENSE, this_machine or machine_id())
            if this_machine is None and _raw_machine_id() == "unknown":
                data = None
    except keycode.KeyFormatError:
        return LicenseStatus(INVALID)
    if data is None:
        return LicenseStatus(WRONG_MACHINE)          # 金鑰格式正確但簽章對不上門市名稱／這台電腦的機器碼
    payload = {"license_id": keycode.license_id(data), "kind": "key", "expires_on": None}
    if kind == keycode.STORE:
        payload["store_name"] = name
    if _ended(conn, payload["license_id"], public_key_b64):
        return LicenseStatus(REVOKED, payload)
    return LicenseStatus(VALID, payload)


def verify_license_key(key, store_name=None, public_key_b64=None, this_machine=None):
    """檢查開發者給的授權金鑰（不寫入）。回傳 (授權編號, 門市名稱顯示寫法或 None)；不對丟 ValidationError。"""
    try:
        kind = keycode.kind_of(key)
        if kind == keycode.STORE:
            name = keycode.store_display(store_name)
            if not name:
                raise ValidationError("請輸入門市名稱（要和開發者產生金鑰時的名稱一樣）")
            data = keycode.verify(_pub(public_key_b64), key, keycode.STORE, keycode.store_binding(name))
            if data is None:
                raise ValidationError("門市名稱和授權金鑰對不上：請確認門市名稱和開發者登記的一字不差"
                                      "（空白、全形半形、英文大小寫不影響），金鑰是整串複製貼上")
            return keycode.license_id(data), name
        data = keycode.verify(_pub(public_key_b64), key, keycode.LICENSE, this_machine or machine_id())
    except keycode.KeyFormatError as e:
        raise ValidationError(str(e)) from None
    if data is None:
        raise ValidationError("授權金鑰不正確：不是發給這台電腦的金鑰，或複製時有字打錯")
    return keycode.license_id(data), None


def activate_license_key(conn, user_id, key, store_name=None, now=None, public_key_b64=None, this_machine=None):
    """寫入授權金鑰（已確認是最高管理員：第一次設定剛建立、或 import_license_key 檢查過權限）。"""
    lid, name = verify_license_key(key, store_name, public_key_b64, this_machine)
    # 契約：被標示停止更新維護的授權仍是有效授權，可以輸入（例如重灌後）
    with transaction(conn):
        set_setting(conn, "license_key", keycode.normalize(key))
        set_setting(conn, "store_name", name or "")
        set_setting(conn, "license_imported_at", clock.ts(now or clock.now()))
        audit.log(conn, user_id, "license.key_import", after={"license_id": lid, "store_name": name},
                  summary=f"輸入授權金鑰（授權編號 {lid}" + (f"，門市「{name}」" if name else "") + "，永久授權）",
                  now=now)
    return lid


def import_license_key(conn, session, key, store_name=None, now=None, public_key_b64=None, this_machine=None):
    """最高管理員在「系統管理 → 授權」輸入門市名稱＋授權金鑰。回傳授權編號。"""
    require(session, "license_import")
    return activate_license_key(conn, session.user_id, key, store_name, now, public_key_b64, this_machine)


def store_name(conn):
    """已授權的門市名稱（門市授權金鑰才有）；沒有回傳空字串。"""
    if not get_setting(conn, "license_key"):
        return ""
    return get_setting(conn, "store_name") or ""


def import_license(conn, session, blob, now=None, public_key_b64=None, this_machine=None):
    """舊版授權檔（v1.0.x 以前，保留給自動測試與舊門市資料用；畫面上改為輸入授權金鑰）。"""
    require(session, "license_import")
    payload = parse_and_verify(blob, public_key_b64)
    if payload is None:
        raise ValidationError("這不是有效的授權檔（簽章不符或檔案種類錯誤），無法匯入")
    machine = payload.get("machine", "*")
    if not machine_matches(machine, this_machine or machine_id()):
        raise ValidationError("這份授權是發給另一台電腦的，請把本機機器碼提供給開發端重新簽發")
    with transaction(conn):
        set_setting(conn, "license_blob", blob.strip())
        set_setting(conn, "license_imported_at", clock.ts(now or clock.now()))
        audit.log(conn, session.user_id, "license.import", after=payload,
                  summary=f"匯入授權（到期日：{payload.get('expires_on') or '不限期'}）", now=now)
    return payload


# ---------- 撤銷清單 ----------

def revocation_url():
    from . import license_key
    return getattr(license_key, "REVOCATION_URL", "")


def record_fetch_failure(conn, error, now=None):
    now = now or clock.now()
    set_setting(conn, "crl_last_attempt", clock.ts(now))
    set_setting(conn, "crl_last_error", str(error)[:200])


def apply_revocation_list(conn, blob, now=None, public_key_b64=None, source="file"):
    """套用撤銷清單。只接受開發端簽章、且比目前保存的更新的版本（防止換回舊清單）。

    source="download"：從網路下載；"file"：手動匯入檔案。回傳 (是否更新, 說明)。
    """
    now = now or clock.now()
    set_setting(conn, "crl_last_attempt", clock.ts(now))
    crl = parse_and_verify(blob, public_key_b64, "revocation_list")
    if crl is None:
        record_fetch_failure(conn, "維護狀態清單簽章不符", now)
        return False, "維護狀態清單簽章不符，已忽略"
    issued = clock.parse_ts(crl["issued_at"])
    current = parse_and_verify(get_setting(conn, "crl_blob"), public_key_b64, "revocation_list")
    if current and issued < clock.parse_ts(current["issued_at"]):
        record_fetch_failure(conn, "收到比目前更舊的維護狀態清單", now)
        return False, "收到比目前更舊的維護狀態清單，已忽略"
    set_setting(conn, "crl_last_success", clock.ts(now))
    set_setting(conn, "crl_last_error", "")
    fresh = now if source == "download" else min(now, issued)
    old_fresh = get_setting(conn, "crl_fresh_at")
    if not old_fresh or fresh > clock.parse_ts(old_fresh):
        set_setting(conn, "crl_fresh_at", clock.ts(fresh))
    if source == "download":
        set_setting(conn, "crl_last_download", clock.ts(now))
    # 開發端的簽發時間是可信時間：本機時間比它早超過 1 天，表示時間被調回
    floor = issued - CRL_CLOCK_SLACK
    last_seen = get_setting(conn, "clock_last_seen")
    if not last_seen or floor > clock.parse_ts(last_seen):
        set_setting(conn, "clock_last_seen", clock.ts(floor))
    if current and current["issued_at"] == crl["issued_at"]:
        return False, "維護狀態清單沒有變動"

    was_ended = check(conn, now, public_key_b64).ended
    lid = (check(conn, now, public_key_b64).payload or {}).get("license_id")
    newly_revoked = bool(lid) and not was_ended and (bool(crl.get("all_ended")) or lid in crl.get("revoked", []))
    with transaction(conn):
        set_setting(conn, "crl_blob", blob.strip())
        audit.log(conn, None, "license.crl_update", after={"issued_at": crl["issued_at"],
                                                           "count": len(crl.get("revoked", [])),
                                                           "all_ended": bool(crl.get("all_ended"))},
                  summary="開發者已經停止更新維護該系統（本軟體仍可正常使用）" if newly_revoked else None,
                  now=now)
    return True, "維護狀態清單已更新"


def revocation_status(conn):
    """系統管理頁顯示用。"""
    crl = parse_and_verify(get_setting(conn, "crl_blob"), None, "revocation_list")
    return {
        "url": revocation_url(),
        "list_issued_at": crl["issued_at"] if crl else None,
        "last_attempt": get_setting(conn, "crl_last_attempt"),
        "last_success": get_setting(conn, "crl_last_success"),
        "last_error": get_setting(conn, "crl_last_error") or None,
    }
