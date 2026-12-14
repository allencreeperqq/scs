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


def fingerprint(conn):
    """稽核指紋：(目前總筆數, 最後一筆 hash 前 16 碼)。印在每月總表上當作紙本證據：
    事後有人刪改紀錄並重算整條鏈，第 N 筆的 hash 就會和紙本上印的不同。"""
    n = conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0]
    row = conn.execute("SELECT hash FROM audit_logs ORDER BY id DESC LIMIT 1").fetchone()
    return n, (row[0][:16] if row else GENESIS[:16])


def check_fingerprint(conn, count, hash_prefix):
    """拿紙本上印的指紋來核對：第 count 筆紀錄的 hash 是否還是那個開頭。回傳 (是否相符, 說明)。"""
    hash_prefix = (hash_prefix or "").strip().lower()
    if count < 1 or len(hash_prefix) < 8:
        return False, "請輸入筆數與至少 8 碼的指紋"
    row = conn.execute("SELECT hash FROM audit_logs ORDER BY id LIMIT 1 OFFSET ?", (count - 1,)).fetchone()
    if row is None:
        return False, f"目前的稽核紀錄不到 {count} 筆：紀錄被刪除過"
    if row[0].startswith(hash_prefix):
        bad = verify_chain(conn)
        return (bad is None), ("相符：第 {} 筆之前的紀錄沒有被改過".format(count) if bad is None
                               else f"指紋相符，但第 {bad} 筆之後的紀錄被改過")
    return False, f"不相符：第 {count} 筆紀錄和紙本上印的不同，表示之前的紀錄被刪改過"


def verify_chain(conn, last=None):
    """回傳第一筆被竄改的 id；全部正確回傳 None。last：只驗最後 N 筆（啟動時快速檢查用）。"""
    prev = GENESIS
    rows = conn.execute("SELECT * FROM audit_logs ORDER BY id")
    if last:
        total = conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0]
        if total > last:
            rows = conn.execute("SELECT * FROM audit_logs ORDER BY id LIMIT -1 OFFSET ?", (total - last,))
            prev = None
    for r in rows:
        if prev is None:                     # 從中間開始：以第一筆記錄的 prev_hash 為起點
            prev = r["prev_hash"]
        expected = _digest(prev, r["ts"], r["user_id"], r["action"], r["entity"], r["entity_id"],
                           r["before_json"], r["after_json"], r["summary"])
        if r["prev_hash"] != prev or r["hash"] != expected:
            return r["id"]
        prev = r["hash"]
    return None


ALWAYS_IN_REPORT = ("payment.migrate",)     # 最高管理員的操作中，一定要列入月報的（資料移植；其他帳號的移植本來就會列入）


def monthly_summary(conn, year, month, include_root=False):
    """月度摘要頁的事件（白話描述），依時間排序。

    最高管理員自己的操作不列入月報（只有最高管理員能在「稽核紀錄」看到），include_root=True 才包含；
    但資料移植（ALWAYS_IN_REPORT）一定列入。
    """
    prefix = f"{year:04d}-{month:02d}-"
    always = ",".join("?" * len(ALWAYS_IN_REPORT))
    return conn.execute(
        "SELECT a.ts, a.summary, u.display_name AS by_name FROM audit_logs a "
        "LEFT JOIN users u ON u.id = a.user_id "
        "WHERE a.summary IS NOT NULL AND a.ts LIKE ? "
        + ("" if include_root else f"AND (u.role IS NULL OR u.role != 'admin' OR a.action IN ({always})) ")
        + "ORDER BY a.id",
        (prefix + "%",) + (() if include_root else ALWAYS_IN_REPORT),
    ).fetchall()
