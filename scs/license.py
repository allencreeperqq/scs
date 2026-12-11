"""授權驗證與撤銷（需求 7）。

所有簽章檔格式：<base64url(payload JSON)>.<base64url(Ed25519 簽章)>，以開發端私鑰簽發。

授權檔 payload：
  {"type": "license", "license_id", "customer", "machine" ("*" 表示不綁機器),
   "issued_at", "expires_on" (null = 不限期，直到開發端撤銷), "features"}
撤銷清單 payload（開發端放在固定網址，門市程式每天「只下載」一次，不上傳任何資料）：
  {"type": "revocation_list", "issued_at": "YYYY-MM-DD HH:MM:SS", "revoked": [license_id, ...]}

「撤銷清單」在畫面與契約上稱為「維護狀態清單」。授權預設「不限期」：開發端把授權編號放進清單
（「從 GitHub 下架授權」）後，門市下載到清單就顯示「開發者已經停止更新維護該系統」。
也可簽發有維護到期日的授權，到期後同樣是停止更新維護。被標示停止更新維護的授權檔仍是有效的授權檔（契約第四條第五項）。

・停止更新維護（被撤銷／到期）：開啟程式時提醒一次，按確定後「所有功能照常使用」，只是不能再更新程式
・沒有授權／授權檔無效／不是這台電腦的授權／系統時間被調回 → 唯讀模式（仍可登入、檢視、匯出報表）
・連不上網路不會影響使用（v0.8 起取消「超過 14 天沒連網就唯讀」）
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

from . import audit, clock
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
    MISSING: "尚未取得授權，系統為唯讀模式：請把本機機器碼傳給開發者，開發者發布授權後幾分鐘內會自動啟用",
    INVALID: "授權檔簽章不符或已損毀，系統為唯讀模式",
    EXPIRED: "開發者已經停止更新維護該系統（維護期限已到），本軟體仍可正常使用，但不再提供程式更新",
    WRONG_MACHINE: "授權不屬於這台電腦，系統為唯讀模式：請把本機機器碼傳給開發者重新發布授權",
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
    """雲端授權用：機器碼的雜湊（公開的授權清單裡不放機器碼本身）。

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

    blob = get_setting(conn, "license_blob")
    if not blob:
        return LicenseStatus(MISSING)
    payload = parse_and_verify(blob, public_key_b64)
    if payload is None:
        return LicenseStatus(INVALID)
    if payload.get("license_id") and payload["license_id"] in _revoked_ids(conn, public_key_b64):
        return LicenseStatus(REVOKED, payload)
    machine = payload.get("machine", "*")
    mine = this_machine or machine_id()
    if machine != "*" and (not machine_matches(machine, mine) or _raw_machine_id() == "unknown" and this_machine is None):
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
    if not machine_matches(machine, this_machine or machine_id()):
        raise ValidationError("這份授權是發給另一台電腦的，請把本機機器碼提供給開發端重新簽發")
    # 契約第四條第五項：被標示停止更新維護的授權檔仍是有效的授權檔，可以匯入（例如重灌後）
    with transaction(conn):
        set_setting(conn, "license_blob", blob.strip())
        set_setting(conn, "license_imported_at", clock.ts(now or clock.now()))
        audit.log(conn, session.user_id, "license.import", after=payload,
                  summary=f"匯入授權（到期日：{payload.get('expires_on') or '不限期'}）", now=now)
    return payload


# ---------- 最高管理員密碼重設檔 ----------

def reset_root_password(conn, blob, new_password, now=None, public_key_b64=None, this_machine=None):
    """最高管理員忘記密碼：用開發端私鑰簽發的「重設檔」重設密碼。

    重設檔綁定本機機器碼、有效期限（通常 3 天）、每份只能用一次（nonce）。
    """
    from .auth import _set_password_raw
    now = now or clock.now()
    p = parse_and_verify(blob, public_key_b64, "root_reset")
    if p is None:
        raise ValidationError("這不是有效的重設檔（簽章不符或檔案種類錯誤）")
    if p.get("machine") != (this_machine or machine_id()):
        raise ValidationError("這份重設檔不是發給這台電腦的，請把本機機器碼提供給開發端")
    if not p.get("expires_at") or now > clock.parse_ts(p["expires_at"]):
        raise ValidationError("這份重設檔已經過期，請向開發端重新申請")
    nonce = p.get("nonce")
    if not isinstance(nonce, str) or len(nonce) < 16:
        raise ValidationError("這份重設檔格式不正確（缺少一次性編號），請向開發者重新申請")
    used = json.loads(get_setting(conn, "used_reset_nonces", "[]"))
    if nonce in used:
        raise ValidationError("這份重設檔已經用過了，每份只能用一次")
    row = conn.execute("SELECT id, display_name FROM users WHERE role = 'admin'").fetchone()
    if row is None:
        raise ValidationError("系統還沒有最高管理員")
    with transaction(conn):
        _set_password_raw(conn, row["id"], new_password)
        set_setting(conn, "used_reset_nonces", json.dumps(used + [p["nonce"]]))
        audit.log(conn, None, "user.root_reset", "user", row["id"], after={"nonce": p["nonce"]},
                  summary=f"使用開發端重設檔重設最高管理員（{row['display_name']}）的密碼", now=now)
    from .auth import _root_password_known
    _root_password_known(conn, new_password, row["id"], now)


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

    lic = parse_and_verify(get_setting(conn, "license_blob"), public_key_b64) or {}
    lid = lic.get("license_id")
    newly_revoked = bool(lid) and lid in crl.get("revoked", []) and lid not in (current or {}).get("revoked", [])
    with transaction(conn):
        set_setting(conn, "crl_blob", blob.strip())
        audit.log(conn, None, "license.crl_update", after={"issued_at": crl["issued_at"],
                                                           "count": len(crl.get("revoked", []))},
                  summary="開發者已經停止更新維護該系統（本軟體仍可正常使用）" if newly_revoked else None,
                  now=now)
    return True, "維護狀態清單已更新"


# ---------- 雲端授權清單（v1.0.1） ----------
#
# 開發者在授權工具簽發時選「發布到 GitHub」：授權（不含門市名稱、機器碼只放雜湊）放進和維護狀態清單同一個
# GitHub Pages 儲存庫的 licenses.txt。門市程式下載整份清單、在本機找出屬於自己的那一份並自動啟用：
# 下載時不送出機器碼或任何資料（契約第三條）。
#   licenses.txt payload：{"type": "license_bundle", "issued_at", "licenses": [授權檔, ...]}

BUNDLE_TYPE = "license_bundle"
BUNDLE_NAME = "licenses.txt"


def license_bundle_url():
    url = revocation_url()
    return url.rsplit("/", 1)[0] + "/" + BUNDLE_NAME if url else ""


def apply_license_bundle(conn, blob, now=None, public_key_b64=None, this_machine=None):
    """套用下載到的授權清單：有屬於這台電腦、而且比目前更新的授權就自動啟用。回傳 (是否有變動, 說明)。"""
    now = now or clock.now()
    set_setting(conn, "lic_bundle_last_attempt", clock.ts(now))
    bundle = parse_and_verify(blob, public_key_b64, BUNDLE_TYPE)
    if bundle is None:
        set_setting(conn, "lic_bundle_last_error", "授權清單簽章不符")
        return False, "授權清單簽章不符，已忽略"
    set_setting(conn, "lic_bundle_last_error", "")
    mine = this_machine or machine_id()
    best = None
    for b in bundle.get("licenses", [])[:5000]:
        p = parse_and_verify(b, public_key_b64)
        if p and p.get("machine", "*") != "*" and machine_matches(p["machine"], mine):
            if best is None or str(p.get("issued_at", "")) > str(best[1].get("issued_at", "")):
                best = (b, p)
    if best is None:
        return False, "授權清單裡還沒有這台電腦的授權"
    cur = parse_and_verify(get_setting(conn, "license_blob"), public_key_b64)
    state = check(conn, now, public_key_b64, this_machine).state
    if cur and state in USABLE_STATES and (cur.get("license_id") == best[1].get("license_id")
                                           or str(cur.get("issued_at", "")) >= str(best[1].get("issued_at", ""))):
        return False, "授權沒有變動"
    p = best[1]
    with transaction(conn):
        set_setting(conn, "license_blob", best[0].strip())
        set_setting(conn, "license_imported_at", clock.ts(now))
        audit.log(conn, None, "license.cloud_import", after=p,
                  summary=f"自動取得開發者在 GitHub 發布的授權（授權編號 {p.get('license_id')}，"
                          f"維護到期日：{p.get('expires_on') or '不限期'}）", now=now)
    return True, "已自動取得開發者發布的授權"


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
