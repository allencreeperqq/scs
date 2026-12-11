"""系統是否可寫入的判定（唯讀模式）。

唯讀原因有兩種：
1. 沒有授權／授權無效／不是這台電腦／時間倒退 → 所有人唯讀（僅最高管理員可匯入授權）
   （授權被開發端撤銷或到期＝停止更新維護，仍可正常使用，不算唯讀）
2. 有日期在當天沒完成 21:00 核對 → 職員唯讀，管理員以上能處理並解除
"""
from dataclasses import dataclass, field

from . import clock, license as lic
from .db import get_setting, set_setting


@dataclass
class SystemStatus:
    license: lic.LicenseStatus
    overdue_days: list = field(default_factory=list)

    def read_only_for(self, session):
        if not self.license.usable:
            return True
        return bool(self.overdue_days) and not (session and session.can("unlock"))

    def reasons(self):
        out = []
        if not self.license.usable:
            out.append(self.license.message)
        if self.overdue_days:
            out.append("以下日期未在當天完成 21:00 核對，需由管理員以上處理後才能恢復："
                       + "、".join(self.overdue_days))
        return out


def ensure_review_start(conn, today):
    """第一次啟動時記錄「從哪天開始要求每日核對」，避免移植的歷史資料被判為未核對。"""
    if get_setting(conn, "review_required_from") is None:
        set_setting(conn, "review_required_from", today.isoformat())


def overdue_days(conn, today):
    start = get_setting(conn, "review_required_from") or today.isoformat()
    rows = conn.execute(
        "SELECT DISTINCT l.lesson_date FROM lessons l "
        "LEFT JOIN daily_reviews r ON r.review_date = l.lesson_date "
        "WHERE l.status != 'cancelled' AND r.review_date IS NULL "
        "AND l.lesson_date >= ? AND l.lesson_date < ? ORDER BY l.lesson_date",
        (start, today.isoformat()),
    ).fetchall()
    return [r[0] for r in rows]


def status(conn, now=None):
    now = now or clock.now()
    ensure_review_start(conn, now.date())
    return SystemStatus(lic.check(conn, now), overdue_days(conn, now.date()))


def require_writable(conn, session, now=None):
    from .errors import ReadOnlyError
    st = status(conn, now)
    if st.read_only_for(session):
        raise ReadOnlyError("系統目前為唯讀模式：" + "；".join(st.reasons()))
