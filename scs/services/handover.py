"""交接事項：任何登入的人都能寫，任何人都能標記完成；刪除限本人或管理員以上（軟刪除，稽核紀錄保留）。"""
from datetime import timedelta

from .. import audit, clock
from ..db import transaction
from ..errors import PermissionDenied, ValidationError
from ._base import need, row_or_error
from ..auth import require

MAX_LEN = 2000


def add_note(conn, session, content, now=None):
    require(session, "handover")
    now = now or clock.now()
    content = need(content, "請輸入交接內容")
    if len(content) > MAX_LEN:
        raise ValidationError(f"內容太長（最多 {MAX_LEN} 字）")
    with transaction(conn):
        cur = conn.execute("INSERT INTO handover_notes(content, created_by, created_at) VALUES (?,?,?)",
                           (content, session.user_id, clock.ts(now)))
        audit.log(conn, session.user_id, "handover.add", "handover", cur.lastrowid, after={"content": content},
                  now=now)
    return cur.lastrowid


def set_done(conn, session, note_id, done=True, now=None):
    require(session, "handover")
    now = now or clock.now()
    n = row_or_error(conn, "SELECT * FROM handover_notes WHERE id = ? AND deleted_at IS NULL", (note_id,),
                     "找不到這筆交接事項")
    with transaction(conn):
        conn.execute("UPDATE handover_notes SET done_at = ?, done_by = ? WHERE id = ?",
                     (clock.ts(now) if done else None, session.user_id if done else None, note_id))
        audit.log(conn, session.user_id, "handover.done" if done else "handover.reopen", "handover", note_id,
                  before={"done_at": n["done_at"]}, now=now)


def delete_note(conn, session, note_id, now=None):
    require(session, "handover")
    now = now or clock.now()
    n = row_or_error(conn, "SELECT * FROM handover_notes WHERE id = ? AND deleted_at IS NULL", (note_id,),
                     "找不到這筆交接事項")
    if n["created_by"] != session.user_id and not session.can("settings"):
        raise PermissionDenied("只能刪除自己寫的交接事項（管理員以上可刪除全部）")
    with transaction(conn):
        conn.execute("UPDATE handover_notes SET deleted_at = ?, deleted_by = ? WHERE id = ?",
                     (clock.ts(now), session.user_id, note_id))
        audit.log(conn, session.user_id, "handover.delete", "handover", note_id, before={"content": n["content"]},
                  now=now)


def list_notes(conn, include_done_days=7, now=None):
    """未完成的全部列出；已完成的只列最近 include_done_days 天。新的在前。"""
    now = now or clock.now()
    since = clock.ts(now - timedelta(days=include_done_days))
    return conn.execute(
        "SELECT h.*, u.display_name AS author, d.display_name AS done_name FROM handover_notes h "
        "JOIN users u ON u.id = h.created_by LEFT JOIN users d ON d.id = h.done_by "
        "WHERE h.deleted_at IS NULL AND (h.done_at IS NULL OR h.done_at >= ?) "
        "ORDER BY h.done_at IS NOT NULL, h.id DESC", (since,)).fetchall()


def open_count(conn):
    return conn.execute("SELECT COUNT(*) FROM handover_notes WHERE deleted_at IS NULL AND done_at IS NULL"
                        ).fetchone()[0]
