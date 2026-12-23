"""資料庫連線與初始化。"""
import sqlite3
from pathlib import Path

SCHEMA_VERSION = 9
SCHEMA_PATH = Path(__file__).with_name("schema.sql")

# (樂器, 教室需具備的設備標籤)
DEFAULT_INSTRUMENTS = [
    ("電吉他", None),
    ("電貝斯", None),
    ("木吉他", None),
    ("鋼琴", "piano"),
    ("Keyboard", None),
    ("唱歌", None),
    ("烏克麗麗", None),
    ("爵士鼓", "drum"),                 # v1.1.6：要在有鼓組的教室上（教室設備標籤填 drum）
    ("DAW", None),                       # v1.1.6：不分級
    ("Hand Craft Guitar", None),         # v1.1.6：不分級
]


def connect(path=":memory:"):
    conn = sqlite3.connect(str(path), isolation_level=None)  # 交易由 transaction() 控制
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if str(path) != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    init_schema(conn)
    return conn


def init_schema(conn):
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    row = conn.execute("SELECT version FROM schema_version").fetchone()
    if row is None:
        conn.execute("INSERT INTO schema_version(version) VALUES (?)", (SCHEMA_VERSION,))
        _seed(conn)
    else:
        if row["version"] < 2:
            _migrate_v2(conn)
        if row["version"] < 3:
            _migrate_v3(conn)
        if row["version"] < 4:
            _migrate_v4(conn)
        if row["version"] < 5:
            _migrate_v5(conn)
        if row["version"] < 6:
            _migrate_v6(conn)
        if row["version"] < 7:
            _migrate_v7(conn)
        if row["version"] < 8:
            _migrate_v8(conn)
        if row["version"] < 9:
            _migrate_v9(conn)


_USERS_V2 = """
CREATE TABLE users_v2 (
    id              INTEGER PRIMARY KEY,
    username        TEXT NOT NULL UNIQUE,
    display_name    TEXT NOT NULL,
    password_hash   TEXT NOT NULL,
    role            TEXT NOT NULL CHECK (role IN ('admin', 'manager', 'staff')),
    is_active       INTEGER NOT NULL DEFAULT 1,
    failed_logins   INTEGER NOT NULL DEFAULT 0,
    locked_until    TEXT,
    created_at      TEXT NOT NULL
)"""


def _migrate_v2(conn):
    """v1 → v2：users.role 允許 'manager'（管理員）。SQLite 不能改 CHECK，只能重建資料表，資料原封不動搬移。"""
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        with transaction(conn):
            conn.execute(_USERS_V2)
            conn.execute("INSERT INTO users_v2 SELECT id, username, display_name, password_hash, role, is_active, "
                         "failed_logins, locked_until, created_at FROM users")
            conn.execute("DROP TABLE users")
            conn.execute("ALTER TABLE users_v2 RENAME TO users")
            conn.execute("CREATE UNIQUE INDEX ux_single_admin ON users(role) WHERE role = 'admin'")
            conn.execute("UPDATE schema_version SET version = 2")
            bad = conn.execute("PRAGMA foreign_key_check").fetchall()
            if bad:
                raise RuntimeError(f"資料庫升級後外鍵檢查失敗：{[tuple(b) for b in bad][:5]}")
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def _seed(conn):
    _add_instruments(conn)


def _add_instruments(conn):
    """建立預設課程（已經有的不重複建立）。不分級的課程只建 1 級。"""
    from .config import SINGLE_LEVEL_COURSES
    for name, tag in DEFAULT_INSTRUMENTS:
        if conn.execute("SELECT 1 FROM instruments WHERE name = ?", (name,)).fetchone():
            continue
        cur = conn.execute("INSERT INTO instruments(name, required_tag) VALUES (?, ?)", (name, tag))
        for level in ((1,) if name in SINGLE_LEVEL_COURSES else (1, 2, 3)):
            conn.execute(
                "INSERT INTO course_types(instrument_id, level) VALUES (?, ?)", (cur.lastrowid, level)
            )


def _migrate_v3(conn):
    """v2 → v3：教室加上 kind（一般教室／練團室）。租借、交接事項兩張新表由 schema.sql 建立。"""
    with transaction(conn):
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(rooms)")}
        if "kind" not in cols:
            conn.execute("ALTER TABLE rooms ADD COLUMN kind TEXT NOT NULL DEFAULT 'lesson' "
                         "CHECK (kind IN ('lesson', 'band'))")
        conn.execute("UPDATE schema_version SET version = 3")


def _add_columns(conn, table, cols):
    have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
    for name, ddl in cols:
        if name not in have:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def _migrate_v4(conn):
    """v3 → v4：老師顏色、學生「休」標籤。"""
    with transaction(conn):
        _add_columns(conn, "teachers", [("color", "TEXT")])
        _add_columns(conn, "students", [("on_leave_at", "TEXT"), ("on_leave_by", "INTEGER REFERENCES users(id)"),
                                        ("on_leave_reason", "TEXT")])
        conn.execute("UPDATE schema_version SET version = 4")


def _migrate_v5(conn):
    """v4 → v5：繳費沖銷、公休／停電豁免核對。"""
    with transaction(conn):
        _add_columns(conn, "payments", [("voided_at", "TEXT"), ("voided_by", "INTEGER REFERENCES users(id)"),
                                        ("void_reason", "TEXT")])
        _add_columns(conn, "daily_reviews", [("exempt_reason", "TEXT")])
        conn.execute("UPDATE schema_version SET version = 5")


def _migrate_v6(conn):
    """v5 → v6：體驗課、資料移植（繳費種類與說明）。"""
    with transaction(conn):
        _add_columns(conn, "payments", [("kind", "TEXT NOT NULL DEFAULT 'periods'"), ("note", "TEXT")])
        conn.execute("UPDATE schema_version SET version = 6")


def _migrate_v8(conn):
    """v7 → v8：新課程（爵士鼓 1～3 級、DAW、Hand Craft Guitar）；學生性別、身分（一般／社團＋社團名稱／社會人士）。"""
    with transaction(conn):
        _add_instruments(conn)
        _add_columns(conn, "students", [("gender", "TEXT"), ("student_type", "TEXT NOT NULL DEFAULT 'general'"),
                                        ("club_name", "TEXT NOT NULL DEFAULT ''")])
        conn.execute("UPDATE schema_version SET version = 8")


def _migrate_v9(conn):
    """v8 → v9：退款（payments.refunded_at）。退款申請的新表由 schema.sql 建立。"""
    with transaction(conn):
        _add_columns(conn, "payments", [("refunded_at", "TEXT")])
        conn.execute("UPDATE schema_version SET version = 9")


def _migrate_v7(conn):
    """v6 → v7：交接／待辦事項的分類與負責人。"""
    with transaction(conn):
        _add_columns(conn, "handover_notes", [("category", "TEXT NOT NULL DEFAULT 'other'"),
                                              ("assignee_id", "INTEGER REFERENCES users(id)")])
        conn.execute("UPDATE schema_version SET version = 7")


class transaction:
    """with transaction(conn): ... — 全部成功才寫入，任何例外即回滾。

    可以巢狀使用：外層已在交易中時，內層改用 SAVEPOINT；內層失敗只回滾內層，外層失敗則全部回滾
    （例如每週批次排課：任何一堂排不進去，整批都不寫入）。
    BEGIN IMMEDIATE 一開始就取得寫入鎖，「檢查衝突 → 寫入」在同一個交易裡完成，不會被別人插隊。
    """
    _counter = 0

    def __init__(self, conn):
        self.conn = conn
        self.savepoint = None

    def __enter__(self):
        if self.conn.in_transaction:
            transaction._counter += 1
            self.savepoint = f"sp_{transaction._counter}"
            self.conn.execute(f"SAVEPOINT {self.savepoint}")
        else:
            self.conn.execute("BEGIN IMMEDIATE")
        return self.conn

    def __exit__(self, exc_type, exc, tb):
        if self.savepoint:
            if exc_type:
                self.conn.execute(f"ROLLBACK TO {self.savepoint}")
            self.conn.execute(f"RELEASE {self.savepoint}")
        else:
            self.conn.execute("ROLLBACK" if exc_type else "COMMIT")
        return False


def get_setting(conn, key, default=None):
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn, key, value):
    conn.execute(
        "INSERT INTO settings(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )
