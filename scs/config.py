"""系統常數。營業時段可由管理員以上在 settings 表覆寫。"""

LESSON_MINUTES = 60          # 每堂 1 小時
SLOT_MINUTE = 30             # 一律從 30 分開始
DEFAULT_FIRST_SLOT = "09:30"
DEFAULT_LAST_SLOT = "19:30"  # 最後一節 19:30–20:30，21:00 核對前結束

LESSONS_PER_PERIOD = 4
DAYS_PER_PERIOD = 30
MAX_PERIODS = 6
TRIAL_DAYS = 30                 # 體驗課（1 堂）的使用期限
MIGRATION_MAX_LESSONS = 200     # 資料移植：一筆最多 200 堂

# 課程英文簡寫（v1.1.6）：顯示成「電吉他2級 EG2」；只有一級的課程直接用簡寫（例如 DAW、HCG）
COURSE_CODES = {
    "電吉他": "EG", "電貝斯": "EB", "木吉他": "AG", "鋼琴": "PN", "Keyboard": "KB", "唱歌": "VO",
    "烏克麗麗": "UK", "爵士鼓": "DR", "DAW": "DAW", "Hand Craft Guitar": "HCG",
}
SINGLE_LEVEL_COURSES = ("DAW", "Hand Craft Guitar")     # 不分級的課程（只有一種）

DAILY_REVIEW_TIME = "21:00"
DEFAULT_EXTENSION_DAYS = 7
EXTENSION_DAY_CHOICES = (7, 14, 21, 30)   # v1.1.4：申請延長時可選的天數

MAX_LOGIN_FAILURES = 5
LOCKOUT_MINUTES = 15
CLOCK_ROLLBACK_TOLERANCE_MINUTES = 10

TS_FMT = "%Y-%m-%d %H:%M:%S"
