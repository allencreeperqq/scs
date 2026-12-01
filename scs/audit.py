"""稽核日誌：只增不改，每筆串接前一筆的雜湊（hash chain）。

summary 欄位是給「月度摘要頁」用的白話描述；只有重要事件才填。
"""
import hashlib
import json

from . import clock

GENESIS = "0" * 64


def _digest(prev_hash, ts, user_id, action, entity, entity_id, before_json, after_json, summary):
    payload = json.dumps(
        [prev_hash, ts, user_id, action, entity, entity_id, before_json, after_json, summary],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def _dump(obj):
    if obj is None:
        return None
    return json.dumps(dict(obj) if not isinstance(obj, (dict, list)) else obj,
                      ensure_ascii=False, sort_keys=True, default=str)


def log(conn, user_id, action, entity=None, entity_id=None, before=None, after=None,
        summary=None, now=None):
    t = clock.ts(now or clock.now())
    row = conn.execute("SELECT hash FROM audit_logs ORDER BY id DESC LIMIT 1").fetchone()
    prev = row["hash"] if row else GENESIS
    bj, aj = _dump(before), _dump(after)
    h = _digest(prev, t, user_id, action, entity, entity_id, bj, aj, summary)
    conn.execute(
        "INSERT INTO audit_logs(ts, user_id, action, entity, entity_id, before_json, after_json,"
        " summary, prev_hash, hash) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (t, user_id, action, entity, entity_id, bj, aj, summary, prev, h),
    )


def verify_chain(conn):
    """回傳第一筆被竄改的 id；全部正確回傳 None。"""
    prev = GENESIS
    for r in conn.execute("SELECT * FROM audit_logs ORDER BY id"):
        expected = _digest(prev, r["ts"], r["user_id"], r["action"], r["entity"], r["entity_id"],
                           r["before_json"], r["after_json"], r["summary"])
        if r["prev_hash"] != prev or r["hash"] != expected:
            return r["id"]
        prev = r["hash"]
    return None


def monthly_summary(conn, year, month, include_root=False):
    """月度摘要頁的事件（白話描述），依時間排序。

    最高管理員自己的操作不列入月報（只有最高管理員能在「稽核紀錄」看到），include_root=True 才包含。
    """
    prefix = f"{year:04d}-{month:02d}-"
    return conn.execute(
        "SELECT a.ts, a.summary, u.display_name AS by_name FROM audit_logs a "
        "LEFT JOIN users u ON u.id = a.user_id "
        "WHERE a.summary IS NOT NULL AND a.ts LIKE ? "
        + ("" if include_root else "AND (u.role IS NULL OR u.role != 'admin') ")
        + "ORDER BY a.id",
        (prefix + "%",),
    ).fetchall()
