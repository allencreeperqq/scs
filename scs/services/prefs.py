"""顯示與操作偏好設定（設定頁）。存在 settings 表，鍵名以 ui. 開頭，全店共用。

修改需要 display_settings 權限（管理員以上）；職員可以看，不能改。唯讀模式下仍可調整。
"""
from .. import audit
from .. import clock
from ..auth import require
from ..db import set_setting, transaction
from ..errors import ValidationError

STATUS_KEYS = ("scheduled", "partial", "completed", "leave", "absent")
STATUS_NAMES = {"scheduled": "已排定", "partial": "一方已到", "completed": "已完成", "leave": "請假", "absent": "缺席"}

DEFAULTS = {
    "font_size": 14,              # 全系統字體大小（px）
    "nav_width": 170,             # 左側選單寬度
    "default_view": "week",       # 日曆預設檢視：day / week / month
    "week_days": 7,               # 週檢視顯示天數：7 = 週一～週日，6 = 週一～週六
    "chip_detail": "full",        # 課堂方塊：full 詳細 / compact 簡潔
    "week_row_height": 48,        # 週／日檢視每個時段最小列高
    "month_row_height": 150,      # 月檢視每週列高
    "month_max_chips": 4,         # 月檢視每天最多顯示幾堂
    "day_columns": "room",        # 日檢視欄位：room 依教室 / teacher 依老師
    "chip_overlap": 80,           # 同一時段多堂課左右排列；欄太窄時最多重疊幾 %（0 = 不重疊，只壓窄）
    "teacher_border": 1,          # 課堂方塊外框用老師顏色
    "idle_logout_minutes": 0,     # 閒置自動登出（0 = 不自動登出）
    "review_popup": 1,            # 21:00 自動跳出核對視窗
    "theme": "light",             # light 淺色 / dark 午夜模式
    "side_transparency": 35,      # 左側選單透明度 %（0 = 不透明；Windows 上會透出模糊的桌面）
    "backup_keep": 30,            # 每日自動備份保留幾份
    "backup_extra_dir": "",       # 第二個備份位置（隨身碟、外接硬碟、NAS），空白 = 不使用
    "new_student_notice": "請告知學生：每期 4 堂課須在 30 天（一個月）內上完，請假不會延長期限；"
                          "第三期繳費享有優惠。",
    # 課堂狀態顏色（背景, 文字）
    "color_scheduled": "#e3edf9,#1d3f66",
    "color_partial": "#fff1c9,#6b4e00",
    "color_completed": "#d6f2de,#145a2a",
    "color_leave": "#ece6f7,#4b3a73",
    "color_absent": "#fbdada,#7a1a1a",
}

CHOICES = {
    "default_view": ("day", "week", "month"),
    "week_days": (6, 7),
    "teacher_border": (0, 1),
    "chip_detail": ("full", "compact"),
    "day_columns": ("room", "teacher"),
    "review_popup": (0, 1),
    "theme": ("light", "dark"),
}
RANGES = {
    "font_size": (11, 22),
    "nav_width": (120, 300),
    "week_row_height": (30, 200),
    "month_row_height": (80, 400),
    "month_max_chips": (1, 12),
    "idle_logout_minutes": (0, 240),
    "chip_overlap": (0, 90),
    "side_transparency": (0, 85),
    "backup_keep": (3, 365),
}


def _cast(key, raw):
    default = DEFAULTS[key]
    try:
        return type(default)(raw)
    except (TypeError, ValueError):
        return default


def get_prefs(conn):
    saved = {r[0][3:]: r[1] for r in conn.execute("SELECT key, value FROM settings WHERE key LIKE 'ui.%'")}
    return {k: _cast(k, saved.get(k, v)) for k, v in DEFAULTS.items()}       # 一次查完（原本每個設定查一次）


def lesson_colors(prefs):
    out = {}
    for k in STATUS_KEYS:
        bg, fg = prefs["color_" + k].split(",")
        out[k] = (bg, fg)
    return out


def _validate(key, value):
    if key not in DEFAULTS:
        raise ValidationError(f"未知的設定項目：{key}")
    value = _cast(key, value)
    if key in CHOICES and value not in CHOICES[key]:
        raise ValidationError(f"{key} 的值不正確")
    if key in RANGES:
        lo, hi = RANGES[key]
        if not lo <= value <= hi:
            raise ValidationError(f"{key} 必須介於 {lo} 到 {hi}")
    if key == "new_student_notice":
        value = str(value).strip()
        if len(value) > 300:
            raise ValidationError("新增學生提醒文字最多 300 字")
    if key.startswith("color_"):
        parts = str(value).split(",")
        if len(parts) != 2 or not all(p.startswith("#") and len(p) == 7 for p in parts):
            raise ValidationError("顏色格式應為 #RRGGBB,#RRGGBB")
    return value


def save_prefs(conn, session, changes, now=None):
    """changes：{鍵: 值}。只寫入有變動的項目。"""
    # 只影響畫面，唯讀模式下也允許調整
    require(session, "display_settings")
    now = now or clock.now()
    current = get_prefs(conn)
    clean = {k: _validate(k, v) for k, v in changes.items()}
    diff = {k: v for k, v in clean.items() if v != current[k]}
    if not diff:
        return {}
    with transaction(conn):
        for k, v in diff.items():
            set_setting(conn, "ui." + k, v)
        audit.log(conn, session.user_id, "settings.display", before={k: current[k] for k in diff}, after=diff,
                  now=now)
    return diff


def reset_prefs(conn, session, now=None):
    return save_prefs(conn, session, dict(DEFAULTS), now)
