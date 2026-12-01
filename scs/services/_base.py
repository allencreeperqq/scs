from .. import clock
from ..auth import require
from ..guard import require_writable


def begin(conn, session, perm, now=None):
    """所有寫入動作的共同前置：檢查權限 + 檢查非唯讀。回傳 now。"""
    now = now or clock.now()
    require(session, perm)
    require_writable(conn, session, now)
    return now


def need(value, message):
    from ..errors import ValidationError
    if value is None or (isinstance(value, str) and not value.strip()):
        raise ValidationError(message)
    return value.strip() if isinstance(value, str) else value


def row_or_error(conn, sql, params, message):
    from ..errors import ValidationError
    row = conn.execute(sql, params).fetchone()
    if row is None:
        raise ValidationError(message)
    return row
