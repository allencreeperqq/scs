"""資料庫連線與初始化。"""
import sqlite3
from pathlib import Path

SCHEMA_VERSION = 4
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
    for name, tag in DEFAULT_INSTRUMENTS:
        cur = conn.execute("INSERT INTO instruments(name, required_tag) VALUES (?, ?)", (name, tag))
        for level in (1, 2, 3):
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


class transaction:
    """with transaction(conn): ... — 全部成功才寫入，任何例外即回滾。"""

    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        self.conn.execute("BEGIN IMMEDIATE")
        return self.conn

    def __exit__(self, exc_type, exc, tb):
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
