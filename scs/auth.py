"""登入、角色與權限。"""
from dataclasses import dataclass, replace
from datetime import timedelta

from . import audit, clock
from .config import LOCKOUT_MINUTES, MAX_LOGIN_FAILURES
from .db import transaction
from .errors import AuthError, PermissionDenied, ValidationError
from .security import burn_time, hash_password, needs_rehash, verify_password

ADMIN_MAX_WAIT_SECONDS = 120      # 最高管理員輸錯太多次：最長只需等 2 分鐘

STAFF_PERMS = frozenset({
    "view", "schedule", "checkin", "leave", "notify",
    "student_create", "student_update", "student_archive",
    "teacher_create", "teacher_update",
    "payment_create", "extension_request", "refund_request",
    "review_sign", "report_export", "rental", "handover",
    "data_migration",          # v1.1.4：資料移植開放給所有帳號（v1.1.5 起只要填原因，每筆都列入月報）
})
# 管理員（第二級）：日常營運上需要主管決定的事
MANAGER_PERMS = frozenset({
    "teacher_archive", "attendance_revoke_completed", "extension_decide",
    "settings", "display_settings", "unlock", "room_manage", "course_manage", "payment_void",
    "report_password",
    "staff_password_reset",    # v1.1.9：重設一般職員的密碼（管理員與最高管理員都可以）
})
# 只有最高管理員（root）：帳號、授權、稽核紀錄、退款核准（v1.1.8）
ROOT_ONLY_PERMS = frozenset({"user_manage", "audit_view", "license_import", "backup_restore", "refund_decide"})
ADMIN_ONLY_PERMS = MANAGER_PERMS | ROOT_ONLY_PERMS   # 舊名稱，保留相容
ROLE_PERMS = {"staff": STAFF_PERMS, "manager": STAFF_PERMS | MANAGER_PERMS,
              "admin": STAFF_PERMS | MANAGER_PERMS | ROOT_ONLY_PERMS}
# 資料庫裡最高管理員的角色值仍是 'admin'
ROLE_LABELS = {"admin": "最高管理員", "manager": "管理員", "staff": "職員"}
ASSIGNABLE_ROLES = ("manager", "staff")


@dataclass(frozen=True)
class Session:
    user_id: int
    username: str
    display_name: str
    role: str

    @property
    def is_admin(self):
        """是否為最高管理員（root）。"""
        return self.role == "admin"

    @property
    def role_label(self):
        return ROLE_LABELS[self.role]

    def can(self, perm):
        return perm in ROLE_PERMS[self.role]


def require(session, perm):
    if session is None:
        raise AuthError("請先登入")
    if not session.can(perm):
        raise PermissionDenied("此操作僅限最高管理員" if perm in ROOT_ONLY_PERMS else "此操作僅限管理員以上")


def has_admin(conn):
    return conn.execute("SELECT 1 FROM users WHERE role = 'admin'").fetchone() is not None


def create_admin(conn, username, display_name, password, now=None):
    """首次安裝時建立唯一的最高管理員。"""
    if has_admin(conn):
        raise ValidationError("最高管理員已存在，系統只允許一個最高管理員")
    uid = _insert_user(conn, None, username, display_name, password, "admin", now)
    _root_password_known(conn, password, uid, now)
    return uid


def create_user(conn, session, username, display_name, password, role="staff", now=None):
    """最高管理員建立「管理員」或「職員」帳號。"""
    require(session, "user_manage")
    if role not in ASSIGNABLE_ROLES:
        raise ValidationError("角色只能是管理員或職員")
    return _insert_user(conn, session.user_id, username, display_name, password, role, now)


def create_staff(conn, session, username, display_name, password, now=None):
    return create_user(conn, session, username, display_name, password, "staff", now)


def set_user_role(conn, session, user_id, role, now=None):
    require(session, "user_manage")
    if role not in ASSIGNABLE_ROLES:
        raise ValidationError("角色只能是管理員或職員")
    row = conn.execute("SELECT role, display_name FROM users WHERE id = ?", (user_id,)).fetchone()
    if row is None:
        raise ValidationError("找不到這個帳號")
    if row["role"] == "admin":
        raise ValidationError("最高管理員的角色不能變更")
    with transaction(conn):
        conn.execute("UPDATE users SET role = ? WHERE id = ?", (role, user_id))
        audit.log(conn, session.user_id, "user.role", "user", user_id, before={"role": row["role"]},
                  after={"role": role}, now=now)


def _insert_user(conn, actor_id, username, display_name, password, role, now):
    username = username.strip()
    if not username:
        raise ValidationError("帳號不可空白")
    from .support import USERNAME, is_support_username
    if is_support_username(username):
        raise ValidationError(f"「{USERNAME}」是保留給開發者備援的帳號名稱，請換一個")
    if conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
        raise ValidationError("帳號已存在")
    pw = hash_password(password)
    with transaction(conn):
        cur = conn.execute(
            "INSERT INTO users(username, display_name, password_hash, role, created_at) VALUES (?,?,?,?,?)",
            (username, display_name, pw, role, clock.ts(now or clock.now())),
        )
        audit.log(conn, actor_id, "user.create", "user", cur.lastrowid,
                  after={"username": username, "role": role},
                  summary=f"建立{ROLE_LABELS[role]}帳號：{display_name}", now=now)
    return cur.lastrowid


def set_user_active(conn, session, user_id, active, now=None):
    require(session, "user_manage")
    if user_id == session.user_id:
        raise ValidationError("不能停用自己的帳號")
    with transaction(conn):
        conn.execute("UPDATE users SET is_active = ? WHERE id = ?", (int(active), user_id))
        audit.log(conn, session.user_id, "user.activate" if active else "user.deactivate",
                  "user", user_id, summary=None, now=now)


def login(conn, username, password, now=None):
    now = now or clock.now()
    row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    if row is None or not row["is_active"]:
        burn_time(password)            # 回應時間和「帳號存在、密碼錯」一致
        # 不記錄輸入的原文（有人會把密碼誤打在帳號欄），只記錄遮蔽後的字串與長度
        masked = (username[:1] + "＊" * max(0, len(username) - 1)) if username else ""
        with transaction(conn):
            audit.log(conn, None, "auth.login_failed",
                      after={"username_masked": masked, "length": len(username or ""),
                             "reason": "停用的帳號" if row is not None else "不存在的帳號"}, now=now)
        raise AuthError("帳號或密碼錯誤")
    if row["locked_until"] and clock.parse_ts(row["locked_until"]) > now:
        raise AuthError(f"登入失敗次數過多，請在 {row['locked_until'][11:19]} 之後再試")
    with transaction(conn):
        if not verify_password(password, row["password_hash"]):
            failures = row["failed_logins"] + 1
            locked = None
            if row["role"] == "admin":
                # 最高管理員只有一個：不整段鎖 15 分鐘（避免被人故意輸錯鎖住），改成逐次加長的短暫等待
                if failures >= MAX_LOGIN_FAILURES:
                    wait = min(ADMIN_MAX_WAIT_SECONDS, 15 * 2 ** (failures - MAX_LOGIN_FAILURES))
                    locked = clock.ts(now + timedelta(seconds=wait))
            elif failures >= MAX_LOGIN_FAILURES:
                locked = clock.ts(now + timedelta(minutes=LOCKOUT_MINUTES))
                failures = 0
            conn.execute("UPDATE users SET failed_logins = ?, locked_until = ? WHERE id = ?",
                         (failures, locked, row["id"]))
            audit.log(conn, row["id"], "auth.login_failed", "user", row["id"], now=now)
            raise_later = AuthError("帳號或密碼錯誤")
        else:
            conn.execute("UPDATE users SET failed_logins = 0, locked_until = NULL WHERE id = ?", (row["id"],))
            if needs_rehash(row["password_hash"]):          # 舊版較弱的雜湊參數：登入成功時自動升級
                conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(password), row["id"]))
            audit.log(conn, row["id"], "auth.login", "user", row["id"], now=now)
            raise_later = None
    if raise_later:
        raise raise_later
    if row["role"] == "admin":
        _root_password_known(conn, password, row["id"], now)
    return Session(row["id"], row["username"], row["display_name"], row["role"])


def logout(conn, session, now=None):
    with transaction(conn):
        audit.log(conn, session.user_id, "auth.logout", "user", session.user_id, now=now)


def reauthenticate(conn, session, password):
    """L3 高風險操作前重新輸入密碼。"""
    row = conn.execute("SELECT password_hash FROM users WHERE id = ?", (session.user_id,)).fetchone()
    if row is None or not verify_password(password or "", row["password_hash"]):
        raise AuthError("密碼錯誤，操作已取消")


def _set_password_raw(conn, user_id, new_password):
    """直接設定密碼（呼叫端負責驗證身分與交易）。同時解除鎖定。"""
    conn.execute("UPDATE users SET password_hash = ?, failed_logins = 0, locked_until = NULL WHERE id = ?",
                 (hash_password(new_password), user_id))


def list_staff(conn, session):
    """可以重設密碼的帳號：一般職員（含停用的）。"""
    require(session, "staff_password_reset")
    return conn.execute("SELECT id, username, display_name, is_active, locked_until FROM users "
                        "WHERE role = 'staff' ORDER BY id").fetchall()


def reset_staff_password(conn, session, user_id, new_password, own_password, now=None):
    """管理員以上幫一般職員重新設定密碼（職員忘記密碼時），同時解除登入鎖定。

    只能用在職員帳號：管理員不能改其他管理員或最高管理員的密碼。要重新輸入操作者自己的密碼，並列入月報。
    """
    require(session, "staff_password_reset")
    row = conn.execute("SELECT role, display_name FROM users WHERE id = ?", (user_id,)).fetchone()
    if row is None:
        raise ValidationError("找不到這個帳號")
    if row["role"] != "staff":
        raise PermissionDenied("只能重設一般職員的密碼")
    reauthenticate(conn, session, own_password)
    with transaction(conn):
        _set_password_raw(conn, user_id, new_password)
        audit.log(conn, session.user_id, "user.password_reset", "user", user_id,
                  summary=f"重設職員密碼：{row['display_name']}", now=now)


MAX_NAME_LEN = 20


def change_own_name(conn, session, new_name, now=None):
    """修改自己的顯示名稱（v1.1.10，任何帳號；登入帳號不變）。回傳換好名稱的 Session。

    名稱會出現在簽到、交接與月報上，所以不能和別人重複，每次修改都列入月報。
    """
    if session is None:
        raise AuthError("請先登入")
    name = " ".join((new_name or "").split())
    if not name:
        raise ValidationError("顯示名稱不可空白")
    if len(name) > MAX_NAME_LEN:
        raise ValidationError(f"顯示名稱最多 {MAX_NAME_LEN} 個字")
    old = conn.execute("SELECT display_name FROM users WHERE id = ?", (session.user_id,)).fetchone()["display_name"]
    if name == old:
        raise ValidationError("名稱沒有改變")
    if conn.execute("SELECT 1 FROM users WHERE display_name = ? COLLATE NOCASE AND id != ?",
                    (name, session.user_id)).fetchone():
        raise ValidationError(f"已經有其他帳號叫「{name}」，請換一個名稱，避免紀錄分不清是誰")
    with transaction(conn):
        conn.execute("UPDATE users SET display_name = ? WHERE id = ?", (name, session.user_id))
        audit.log(conn, session.user_id, "user.rename", "user", session.user_id, before={"display_name": old},
                  after={"display_name": name}, summary=f"修改顯示名稱：{old} → {name}", now=now)
    return replace(session, display_name=name)


def change_password(conn, session, old_password, new_password, now=None):
    """修改自己的密碼（任何帳號），要先輸入目前的密碼。"""
    reauthenticate(conn, session, old_password)
    if new_password == old_password:
        raise ValidationError("新密碼和目前的密碼一樣，請換一個")
    pw = hash_password(new_password)
    with transaction(conn):
        conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (pw, session.user_id))
        audit.log(conn, session.user_id, "user.password_change", "user", session.user_id, now=now)
    if session.role == "admin":
        _root_password_known(conn, new_password, session.user_id, now)


def _root_password_known(conn, password, user_id, now=None):
    """最高管理員的密碼已知：報表 PDF 的加密金鑰跟著換成這個密碼（報表密碼＝最高管理員密碼）。"""
    from . import backup_crypto
    from .services import report_lock
    report_lock.sync_root_password(conn, password, user_id, now)
    try:
        backup_crypto.sync_root_password(conn, password)      # 第二備份位置的加密備份也用這個密碼包裝金鑰
    except ValueError:
        pass
