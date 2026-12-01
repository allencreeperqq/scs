#!/usr/bin/env python3
"""建立展示／測試用資料庫（假資料）。僅供開發測試，不可用於正式門市資料。

  python tools/seed_demo.py --db demo.db --key ~/.scs/developer_private.key

測試帳號（僅存在於展示資料庫）：
  最高管理員  demo_admin / demo-admin-1234
  職員        demo_staff / demo-staff-1234
"""
import argparse
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scs import auth, db, license as lic  # noqa: E402
from scs.services import attendance, leave, lessons, payments, people  # noqa: E402
from tools.license_tool import load_key, sign  # noqa: E402

ADMIN = ("demo_admin", "老闆（展示）", "demo-admin-1234")
STAFF = ("demo_staff", "櫃台小美（展示）", "demo-staff-1234")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="demo.db")
    ap.add_argument("--key", default=str(Path.home() / ".scs" / "developer_private.key"))
    a = ap.parse_args()
    if Path(a.db).exists():
        sys.exit(f"{a.db} 已存在，請先刪除")
    conn = db.connect(a.db)
    now = datetime.now().replace(second=0, microsecond=0)
    today = now.date()
    auth.create_admin(conn, *ADMIN)
    admin = auth.login(conn, ADMIN[0], ADMIN[2])
    blob = sign(load_key(a.key), {"type": "license", "license_id": "DEMO", "customer": "展示門市", "machine": "*",
                                  "issued_at": today.isoformat(),
                                  "expires_on": None, "features": ["all"]})
    lic.import_license(conn, admin, blob)
    auth.create_staff(conn, admin, *STAFF)
    staff = auth.login(conn, STAFF[0], STAFF[2])

    rooms = [people.create_room(conn, admin, n, t) for n, t in
             (("A 教室", "amp"), ("B 教室", "amp"), ("C 教室", ""), ("鋼琴教室", "piano"))]
    ct = {(r["instrument"], r["level"]): r["id"] for r in people.list_course_types(conn)}
    teachers = {
        "陳老師": people.create_teacher(conn, staff, "陳老師", [ct[("電吉他", l)] for l in (1, 2, 3)]
                                     + [ct[("木吉他", 1)]], phone="0911222333"),
        "林老師": people.create_teacher(conn, staff, "林老師", [ct[("鋼琴", l)] for l in (1, 2, 3)]
                                     + [ct[("Keyboard", 1)]], phone="0922333444"),
        "張老師": people.create_teacher(conn, staff, "張老師", [ct[("唱歌", l)] for l in (1, 2)]
                                     + [ct[("烏克麗麗", 1)]], phone="0933444555"),
        "黃老師": people.create_teacher(conn, staff, "黃老師", [ct[("電貝斯", l)] for l in (1, 2)], phone="0944555666"),
    }
    plan = [("王小明", "電吉他", 1, "陳老師", 0, "14:30", 0), ("李小華", "鋼琴", 2, "林老師", 0, "15:30", 3),
            ("陳大文", "唱歌", 1, "張老師", 1, "16:30", 2), ("林美美", "電貝斯", 1, "黃老師", 2, "17:30", 1),
            ("張志明", "木吉他", 1, "陳老師", 3, "18:30", 2), ("黃雅婷", "鋼琴", 1, "林老師", 4, "10:30", 3),
            ("吳家豪", "烏克麗麗", 1, "張老師", 5, "13:30", 2), ("周子涵", "電吉他", 2, "陳老師", 1, "19:30", 0)]
    mon = today - timedelta(days=today.weekday())
    first_ids = []
    for i, (name, inst, lvl, tname, wd, slot, room_i) in enumerate(plan):
        sid = people.create_student(conn, staff, name, f"201{i % 9}-0{(i % 9) + 1}-15", f"09{i}{i}123{i}56{i}")
        eid = people.create_enrollment(conn, staff, sid, ct[(inst, lvl)], teachers[tname])
        payments.create_payment(conn, staff, eid, 2 if i % 2 else 1, 3200 * (2 if i % 2 else 1),
                                paid_on=(mon - timedelta(days=7)).isoformat())
        ids = lessons.schedule_weekly(conn, staff, eid, mon - timedelta(days=7) + timedelta(days=wd), slot,
                                      rooms[room_i], 4)
        first_ids.append(ids)
    # 今天以前的課：大多完成、一堂缺席
    past = conn.execute("SELECT * FROM lessons WHERE lesson_date < ? ORDER BY lesson_date, start_time",
                        (today.isoformat(),)).fetchall()
    for i, les in enumerate(past):
        t = datetime.combine(date.fromisoformat(les["lesson_date"]), datetime.strptime(les["start_time"], "%H:%M").time())
        if i == 3:
            conn.execute("UPDATE lessons SET status = 'absent', status_note = '未事先請假，缺席扣堂' WHERE id = ?",
                         (les["id"],))
            continue
        for party in ("student", "teacher"):
            conn.execute("INSERT INTO attendance(lesson_id, party, checked_at, checked_by, device) VALUES (?,?,?,?,?)",
                         (les["id"], party, (t - timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S"), staff.user_id,
                          "demo"))
        conn.execute("UPDATE lessons SET status = 'completed' WHERE id = ?", (les["id"],))
    for d in sorted({r[0] for r in conn.execute("SELECT lesson_date FROM lessons WHERE lesson_date < ?",
                                                (today.isoformat(),))}):
        conn.execute("INSERT INTO daily_reviews(review_date, reviewed_by, reviewed_at) VALUES (?,?,?)",
                     (d, staff.user_id, d + " 21:05:00"))
    db.set_setting(conn, "review_required_from", today.isoformat())
    # 下週：一堂學生事先請假
    leave.request_leave(conn, staff, first_ids[2][2], "student", "事假", "LINE", "家庭旅遊")
    print(f"已建立展示資料庫：{a.db}")


if __name__ == "__main__":
    main()
