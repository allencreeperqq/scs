"""更新後顯示給使用者的版本說明（登入前的小視窗與「設定 → 程式更新」）。"""
from .db import get_setting, set_setting

SEEN_KEY = "release_notes_seen"

# 版本 → 重點（新的在上面）
NOTES = {
    "1.1.8": (
        "點一下學生的報名課程，就能編輯或刪除",
        "已繳費的報名可以申請退款，由最高管理員核准",
        "學生頁可以依老師篩選，直接看他目前的學生",
        "繳費、編輯資料、報名課程移到第一排，更好按",
        "更新後第一次開啟，會顯示這次更新了什麼",
    ),
}


def _v(version):
    return tuple(int(x) for x in version.split("."))


def text(version):
    """單行文字（設定頁與更新說明用）。"""
    return "\n".join(f"・{x}" for x in NOTES.get(version, ()))


def mark_seen(conn, version):
    set_setting(conn, SEEN_KEY, version)


def unseen(conn, version):
    """還沒看過的說明 [(版本, 重點)]，新的在前。跳過幾版才更新時，中間各版也會列出；沒有紀錄就只列目前這版。"""
    seen = get_setting(conn, SEEN_KEY)
    if seen is None:
        return [(version, NOTES[version])] if version in NOTES else []
    return [(v, NOTES[v]) for v in sorted(NOTES, key=_v, reverse=True) if _v(seen) < _v(v) <= _v(version)]
