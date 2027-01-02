"""交接／待辦事項：任何登入的人都能寫、標記完成；刪除限本人或管理員以上（軟刪除，稽核紀錄保留）。

v1.1.5：每筆有「分類」（課程調動、顧客服務、維修工程、店面事務、特殊事件、其他），
可以「指定由某位同事處理」（也可以不指定）；分類與負責人任何人都能改，每次修改都寫稽核紀錄。
"""
from datetime import timedelta

from .. import audit, clock
from ..db import transaction
from ..errors import PermissionDenied, ValidationError
from ._base import need, row_or_error
from ..auth import require

MAX_LEN = 2000

# (代碼, 名稱, 顏色)；順序就是畫面上的順序
CATEGORIES = (
    ("course", "課程調動", "#0a84ff"),
    ("service", "顧客服務", "#34c759"),
    ("repair", "維修工程", "#ff9500"),
    ("store", "店面事務", "#af52de"),
    ("special", "特殊事件", "#ff3b30"),
    ("other", "其他", "#8e8e93"),
)
CATEGORY_LABELS = {k: n for k, n, _ in CATEGORIES}
CATEGORY_COLORS = {k: c for k, _, c in CATEGORIES}


def _category(category):
    if category not in CATEGORY_LABELS:
        raise ValidationError("請選擇待辦事項的分類")
    return category


def _content(content):
    content = need(content, "請輸入交接內容")
    if len(content) > MAX_LEN:
        raise ValidationError(f"內容太長（最多 {MAX_LEN} 字）")
    return content


def _assignee(conn, assignee_id):
    if assignee_id is None:
        return None
    row = conn.execute("SELECT id FROM users WHERE id = ? AND is_active = 1", (assignee_id,)).fetchone()
    if row is None:
        raise ValidationError("找不到要指定的同事（可能已停用）")
    return row["id"]


def assignable_users(conn):
    """可以被指定處理的同事：啟用中的帳號（不含開發者備援帳號）。"""
    from ..support import USERNAME
    return conn.execute("SELECT id, display_name, role FROM users WHERE is_active = 1 AND lower(username) != ? "
                        "ORDER BY CASE role WHEN 'staff' THEN 0 WHEN 'manager' THEN 1 ELSE 2 END, id",
                        (USERNAME,)).fetchall()


def add_note(conn, session, content, category="other", assignee_id=None, now=None):
    require(session, "handover")
    now = now or clock.now()
    content = _content(content)
    category = _category(category)
    assignee_id = _assignee(conn, assignee_id)
    with transaction(conn):
        cur = conn.execute("INSERT INTO handover_notes(content, created_by, created_at, category, assignee_id) "
                           "VALUES (?,?,?,?,?)", (content, session.user_id, clock.ts(now), category, assignee_id))
        audit.log(conn, session.user_id, "handover.add", "handover", cur.lastrowid,
                  after={"content": content, "category": category, "assignee_id": assignee_id}, now=now)
    return cur.lastrowid


def _open_note(conn, note_id):
    return row_or_error(conn, "SELECT * FROM handover_notes WHERE id = ? AND deleted_at IS NULL", (note_id,),
                        "找不到這筆交接事項")


def can_edit(session, note):
    """能不能改文字、刪除：自己寫的，或管理員以上。"""
    return note["created_by"] == session.user_id or session.can("settings")


def update_note(conn, session, note_id, category=None, assignee_id=..., now=None, content=None):
    """改分類、負責人（任何人；assignee_id=None 表示改成不指定，不傳表示不變）或文字（v1.1.10，限本人或管理員以上）。"""
    require(session, "handover")
    now = now or clock.now()
    n = _open_note(conn, note_id)
    new = {"category": n["category"] if category is None else _category(category),
           "assignee_id": n["assignee_id"] if assignee_id is ... else _assignee(conn, assignee_id)}
    if content is not None:
        if not can_edit(session, n):
            raise PermissionDenied("只能修改自己寫的交接事項（管理員以上可修改全部）")
        if n["done_at"]:
            raise ValidationError("這筆已經完成了，要修改請先取消「完成」")
    new["content"] = n["content"] if content is None else _content(content)
    before = {k: n[k] for k in new}
    if new == before:
        return False
    with transaction(conn):
        conn.execute("UPDATE handover_notes SET category = ?, assignee_id = ?, content = ? WHERE id = ?",
                     (new["category"], new["assignee_id"], new["content"], note_id))
        audit.log(conn, session.user_id, "handover.update", "handover", note_id, before={k: before[k] for k in new if new[k] != before[k]},
                  after={k: v for k, v in new.items() if v != before[k]}, now=now)
    return True


def set_done(conn, session, note_id, done=True, now=None):
    require(session, "handover")
    now = now or clock.now()
    n = _open_note(conn, note_id)
    with transaction(conn):
        conn.execute("UPDATE handover_notes SET done_at = ?, done_by = ? WHERE id = ?",
                     (clock.ts(now) if done else None, session.user_id if done else None, note_id))
        audit.log(conn, session.user_id, "handover.done" if done else "handover.reopen", "handover", note_id,
                  before={"done_at": n["done_at"]}, now=now)


def delete_note(conn, session, note_id, now=None):
    require(session, "handover")
    now = now or clock.now()
    n = _open_note(conn, note_id)
    if not can_edit(session, n):
        raise PermissionDenied("只能刪除自己寫的交接事項（管理員以上可刪除全部）")
    with transaction(conn):
        conn.execute("UPDATE handover_notes SET deleted_at = ?, deleted_by = ? WHERE id = ?",
                     (clock.ts(now), session.user_id, note_id))
        audit.log(conn, session.user_id, "handover.delete", "handover", note_id, before={"content": n["content"]},
                  now=now)


def list_notes(conn, include_done_days=7, now=None, category=None, assignee_id=None):
    """未完成的全部列出；已完成的只列最近 include_done_days 天。新的在前。

    category：只列某一類；assignee_id：只列指定給某人的。
    """
    now = now or clock.now()
    since = clock.ts(now - timedelta(days=include_done_days))
    where, params = ["h.deleted_at IS NULL", "(h.done_at IS NULL OR h.done_at >= ?)"], [since]
    if category:
        where.append("h.category = ?")
        params.append(category)
    if assignee_id is not None:
        where.append("h.assignee_id = ?")
        params.append(assignee_id)
    return conn.execute(
        "SELECT h.*, u.display_name AS author, d.display_name AS done_name, a.display_name AS assignee "
        "FROM handover_notes h JOIN users u ON u.id = h.created_by LEFT JOIN users d ON d.id = h.done_by "
        "LEFT JOIN users a ON a.id = h.assignee_id "
        f"WHERE {' AND '.join(where)} ORDER BY h.done_at IS NOT NULL, h.id DESC", params).fetchall()


def open_count(conn, assignee_id=None):
    sql = "SELECT COUNT(*) FROM handover_notes WHERE deleted_at IS NULL AND done_at IS NULL"
    if assignee_id is None:
        return conn.execute(sql).fetchone()[0]
    return conn.execute(sql + " AND assignee_id = ?", (assignee_id,)).fetchone()[0]
