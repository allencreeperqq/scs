"""授權驗證與撤銷（需求 7）。

所有簽章檔格式：<base64url(payload JSON)>.<base64url(Ed25519 簽章)>，以開發端私鑰簽發。

授權檔 payload：
  {"type": "license", "license_id", "customer", "machine" ("*" 表示不綁機器),
   "issued_at", "expires_on" (null = 不限期，直到開發端撤銷), "features"}
撤銷清單 payload（開發端放在固定網址，門市程式每天「只下載」一次，不上傳任何資料）：
  {"type": "revocation_list", "issued_at": "YYYY-MM-DD HH:MM:SS", "revoked": [license_id, ...]}

授權預設「不限期」：只有開發端主動撤銷（發布撤銷清單）後，門市下載到清單才會失效。
也可簽發有到期日的授權（例如試用期）。

授權無效／過期／被撤銷／系統時間倒退 → 唯讀模式（仍可登入、檢視、匯出報表）。
"""
import base64
import hashlib
import json
import platform
import sys
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from . import audit, clock
from .auth import require
from .config import CLOCK_ROLLBACK_TOLERANCE_MINUTES
from .db import get_setting, set_setting, transaction
from .errors import ValidationError
from .license_key import PUBLIC_KEY_B64

VALID, MISSING, INVALID, EXPIRED, WRONG_MACHINE, CLOCK_ROLLBACK, REVOKED = (
    "valid", "missing", "invalid", "expired", "wrong_machine", "clock_rollback", "revoked")

EXPIRY_WARNING_DAYS = 30           # 到期前 30 天開始提醒
CRL_CLOCK_SLACK = timedelta(days=1)  # 撤銷清單時間比本機晚超過 1 天 → 視為本機時間被調回

MESSAGES = {
    VALID: "授權有效",
    MISSING: "尚未匯入授權，系統為唯讀模式",
    INVALID: "授權檔簽章不符或已損毀，系統為唯讀模式",
    EXPIRED: "授權已到期，系統為唯讀模式，請聯絡開發端",
    WRONG_MACHINE: "授權不屬於這台電腦，系統為唯讀模式",
    CLOCK_ROLLBACK: "偵測到系統時間被調回，系統為唯讀模式",
    REVOKED: "開發端已停止此授權，系統為唯讀模式，請聯絡開發端",
}


@dataclass(frozen=True)
class LicenseStatus:
    state: str
    payload: dict | None = None

    @property
    def ok(self):
        return self.state == VALID

    @property
    def expiry_text(self):
        if not self.payload:
            return "—"
        return self.payload.get("expires_on") or "不限期（直到開發端撤銷）"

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
            return f"授權將於 {self.payload['expires_on']} 到期（剩 {self.days_left(today)} 天），請聯絡開發端續約"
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
    for p in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
        try:
            return Path(p).read_text(encoding="ascii").strip()
        except OSError:
            continue
    return platform.node()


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


def check(conn, now=None, public_key_b64=None, this_machine=None):
    now = now or clock.now()
    last_seen = get_setting(conn, "clock_last_seen")
    if last_seen and now < clock.parse_ts(last_seen) - timedelta(minutes=CLOCK_ROLLBACK_TOLERANCE_MINUTES):
        return LicenseStatus(CLOCK_ROLLBACK)
    if not last_seen or now > clock.parse_ts(last_seen):
        set_setting(conn, "clock_last_seen", clock.ts(now))

    blob = get_setting(conn, "license_blob")
    if not blob:
        return LicenseStatus(MISSING)
    payload = parse_and_verify(blob, public_key_b64)
    if payload is None:
        return LicenseStatus(INVALID)
    if payload.get("license_id") and payload["license_id"] in _revoked_ids(conn, public_key_b64):
        return LicenseStatus(REVOKED, payload)
    machine = payload.get("machine", "*")
    if machine != "*" and machine != (this_machine or machine_id()):
        return LicenseStatus(WRONG_MACHINE, payload)
    if payload.get("expires_on") and now.date() > clock.parse_date(payload["expires_on"]):
        return LicenseStatus(EXPIRED, payload)
    return LicenseStatus(VALID, payload)


def import_license(conn, session, blob, now=None, public_key_b64=None, this_machine=None):
    """最高管理員匯入開發端寄來的授權檔。"""
    require(session, "license_import")
    payload = parse_and_verify(blob, public_key_b64)
    if payload is None:
        raise ValidationError("這不是有效的授權檔（簽章不符或檔案種類錯誤），無法匯入")
    machine = payload.get("machine", "*")
    if machine != "*" and machine != (this_machine or machine_id()):
        raise ValidationError("這份授權是發給另一台電腦的，請把本機機器碼提供給開發端重新簽發")
    if payload.get("license_id") and payload["license_id"] in _revoked_ids(conn, public_key_b64):
        raise ValidationError("這份授權已被開發端撤銷")
    with transaction(conn):
        set_setting(conn, "license_blob", blob.strip())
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


def apply_revocation_list(conn, blob, now=None, public_key_b64=None):
    """套用下載到的撤銷清單。只接受開發端簽章、且比目前保存的更新的版本（防止換回舊清單）。

    回傳 (是否更新, 說明)。
    """
    now = now or clock.now()
    set_setting(conn, "crl_last_attempt", clock.ts(now))
    crl = parse_and_verify(blob, public_key_b64, "revocation_list")
    if crl is None:
        record_fetch_failure(conn, "撤銷清單簽章不符", now)
        return False, "撤銷清單簽章不符，已忽略"
    issued = clock.parse_ts(crl["issued_at"])
    current = parse_and_verify(get_setting(conn, "crl_blob"), public_key_b64, "revocation_list")
    if current and issued < clock.parse_ts(current["issued_at"]):
        record_fetch_failure(conn, "收到比目前更舊的撤銷清單", now)
        return False, "收到比目前更舊的撤銷清單，已忽略"
    set_setting(conn, "crl_last_success", clock.ts(now))
    set_setting(conn, "crl_last_error", "")
    # 開發端的簽發時間是可信時間：本機時間比它早超過 1 天，表示時間被調回
    floor = issued - CRL_CLOCK_SLACK
    last_seen = get_setting(conn, "clock_last_seen")
    if not last_seen or floor > clock.parse_ts(last_seen):
        set_setting(conn, "clock_last_seen", clock.ts(floor))
    if current and current["issued_at"] == crl["issued_at"]:
        return False, "撤銷清單沒有變動"

    lic = parse_and_verify(get_setting(conn, "license_blob"), public_key_b64) or {}
    lid = lic.get("license_id")
    newly_revoked = bool(lid) and lid in crl.get("revoked", []) and lid not in (current or {}).get("revoked", [])
    with transaction(conn):
        set_setting(conn, "crl_blob", blob.strip())
        audit.log(conn, None, "license.crl_update", after={"issued_at": crl["issued_at"],
                                                           "count": len(crl.get("revoked", []))},
                  summary="開發端已撤銷本系統授權，系統進入唯讀模式" if newly_revoked else None, now=now)
    return True, "撤銷清單已更新"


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
