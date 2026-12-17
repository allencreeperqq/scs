"""模擬資料：產生一份「像真的在用」的資料庫，用來測試與展示。

・1000 筆學生（約 360 位在學、其餘為舊生／只詢問／未繳費／已刪除），20 位老師，8 間教室＋2 間練團室
・從兩個月前開始，一天一天模擬：繳費、排課、簽到、請假、調課、缺席扣堂、老師請假與延長到期日、
  每日 21:00 核對（含一天逾期補核對）、團室租借與是否來練、交接事項、通知確認
・全部透過正式的服務函式寫入，所有業務規則都會檢查（不是直接塞資料）
・每位學生的備註欄寫著他的「模擬情境」，方便對照

只寫入指定的模擬資料庫檔案（預設 simulation.db），不會碰正式資料庫。
"""
import random
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta
from pathlib import Path

from . import auth, clock, db
from .errors import SCSError
from .services import attendance, handover, leave, lessons, payments, people, rentals, review

SIM_ACCOUNTS = [  # (帳號, 密碼, 名稱, 角色) — 只用於模擬資料庫
    ("root", "sim-root-1234", "模擬老闆", "admin"),
    ("manager", "sim-manager-1234", "陳主任", "manager"),
    ("staff1", "sim-staff-1234", "早班小美", "staff"),
    ("staff2", "sim-staff-1234", "晚班阿哲", "staff"),
]

ACTIVE_SCENARIOS = [
    "正常上課（每次都到）",
    "事先請假，已安排調課",
    "事先請假，尚未安排調課",
    "臨時請假（課堂開始後才登記，需密碼）",
    "無故缺席（扣堂，老師不計薪）",
    "老師請假，已補課並核准延長到期日",
    "老師請假，延長到期日申請待核准",
    "老師請假，延長到期日申請被駁回",
    "當天忘記簽到，21:00 核對時才補簽",
    "一次繳 6 期的長期學生",
    "同時學兩種樂器",
    "中途更換老師",
    "有課堂被取消",
    "堂數用完、尚未續繳（剩 0 堂）",
    "本月新生",
    "隔週上課，到期前還有未排的堂數",
    "繳費過期，剩餘堂數作廢後才續繳",
    "退班（取消後續課程並刪除學生）",
    "休（長期不來上課，資料保留）",
]
FORMER_SCENARIOS = [
    ("舊生：只建檔詢問，沒有報名", 250),
    ("舊生：已報名但沒有繳費", 120),
    ("舊生：繳費後沒來上課，到期作廢", 150),
    ("舊生：已刪除（搬家／不想學了）", 120),
]

SURNAMES = "陳林黃張李王吳劉蔡楊許鄭謝洪郭邱曾廖賴徐周葉蘇莊呂江何蕭羅高潘簡朱鍾游彭詹胡施沈余盧梁趙顏柯翁魏孫戴"
GIVEN = "宇承恩柏翰品妤芯語雅婷佳怡家豪冠廷子晴思妍俊傑宜蓁彥廷心怡宥辰欣妤育誠詠晴采潔昱安書瑋晨希禹睿亦凡沛蓉"
BANDS = ["夜行者", "黑膠時代", "藍色星期一", "第七號公路", "回聲樂團", "紙飛機", "午後雷陣雨", "鐵道少年", "霓虹燈下",
         "海風", "迴轉壽司", "城市散步", "白日夢", "失眠飛行", "南方以南"]

TEACHERS = [  # (姓名, [(樂器, 等級...)])
    ("陳雅琴", [("鋼琴", 1, 2, 3), ("Keyboard", 1, 2)]), ("林美惠", [("鋼琴", 1, 2, 3)]),
    ("黃詩涵", [("鋼琴", 1, 2), ("Keyboard", 1, 2, 3)]), ("張惠如", [("鋼琴", 1, 2, 3)]),
    ("吳佩珊", [("鋼琴", 1, 2), ("唱歌", 1)]),
    ("劉建宏", [("電吉他", 1, 2, 3), ("木吉他", 1, 2)]), ("蔡志明", [("電吉他", 1, 2, 3)]),
    ("楊家豪", [("電吉他", 1, 2), ("木吉他", 1, 2, 3)]), ("許文傑", [("木吉他", 1, 2, 3), ("烏克麗麗", 1, 2)]),
    ("鄭宇軒", [("電吉他", 1, 2, 3), ("電貝斯", 1)]),
    ("謝明哲", [("電貝斯", 1, 2, 3)]), ("洪志偉", [("電貝斯", 1, 2), ("電吉他", 1)]),
    ("郭淑芬", [("唱歌", 1, 2, 3)]), ("邱怡君", [("唱歌", 1, 2, 3)]), ("曾郁婷", [("唱歌", 1, 2)]),
    ("廖心怡", [("唱歌", 1, 2, 3), ("烏克麗麗", 1)]),
    ("賴佳蓉", [("烏克麗麗", 1, 2, 3), ("木吉他", 1)]), ("徐子晴", [("烏克麗麗", 1, 2), ("唱歌", 1)]),
    ("周柏翰", [("Keyboard", 1, 2, 3), ("鋼琴", 1)]), ("葉承恩", [("Keyboard", 1, 2), ("電吉他", 1)]),
]
INSTRUMENT_WEIGHTS = {"鋼琴": 30, "電吉他": 18, "木吉他": 12, "唱歌": 18, "烏克麗麗": 8, "電貝斯": 6, "Keyboard": 8}
ROOMS = [("A 教室", "amp", "lesson"), ("B 教室", "amp", "lesson"), ("C 教室", "", "lesson"), ("D 教室", "", "lesson"),
         ("E 教室", "amp", "lesson"), ("鋼琴教室 1", "piano", "lesson"), ("鋼琴教室 2", "piano", "lesson"),
         ("鋼琴教室 3", "piano", "lesson"), ("練團室 1", "amp,drum", "band"), ("練團室 2", "amp,drum", "band")]

N_ACTIVE = 360
HORIZON_DAYS = 14          # 排課往前排兩週（跟現場習慣一樣）
SIM_DAYS = 62


@contextmanager
def _skip_read_only_guard():
    """產生資料時暫停「唯讀檢查」（模擬資料庫一開始沒有授權）；產生完立刻恢復，程式執行時規則照常。"""
    from .services import _base
    orig = _base.require_writable
    _base.require_writable = lambda *a, **k: None
    try:
        yield
    finally:
        _base.require_writable = orig


def at(d, hhmm):
    return datetime.combine(d, time.fromisoformat(hhmm))


class Simulator:
    def __init__(self, conn, now, seed=7, progress=None, n_students=1000):
        self.conn, self.now = conn, now
        self.rnd = random.Random(seed)
        self.progress = progress or (lambda pct, text: None)
        self.n_students = n_students
        self.start = now.date() - timedelta(days=SIM_DAYS)
        self.used_names = set()
        self.pattern_teacher = set()     # (teacher_id, weekday, slot)
        self.pattern_room = set()        # (room_id, weekday, slot)
        self.students = []               # 在學學生的設定 dict
        self.skip_review_day = now.date() - timedelta(days=9)
        self.stats = {}

    # ---------- 基本資料 ----------
    def name(self):
        while True:
            n = self.rnd.choice(SURNAMES) + "".join(self.rnd.sample(GIVEN, 2))
            if n not in self.used_names:
                self.used_names.add(n)
                return n

    def phone(self):
        return f"09{self.rnd.randint(10, 99)}-{self.rnd.randint(100, 999)}-{self.rnd.randint(100, 999)}"

    def setup(self):
        c = self.conn
        t0 = at(self.start - timedelta(days=1), "09:00")
        db.set_setting(c, "review_required_from", self.start.isoformat())
        self.pw = {}
        self.users = {}
        root_name, root_pw = SIM_ACCOUNTS[0][0], SIM_ACCOUNTS[0][1]
        auth.create_admin(c, root_name, SIM_ACCOUNTS[0][2], root_pw, now=t0)
        root = auth.login(c, root_name, root_pw, now=t0)
        from . import agreement
        agreement.accept(c, root.user_id, now=t0)        # 模擬資料每次都重新產生：契約視為已同意，不再跳出
        from . import rescue
        rescue.issue(c, root.user_id, now=t0)            # 模擬資料：救援碼不顯示（不會再跳出補發視窗）
        for u, pw, disp, role in SIM_ACCOUNTS[1:]:
            auth.create_user(c, root, u, disp, pw, role, now=t0)
        for u, pw, disp, role in SIM_ACCOUNTS:
            self.users[u] = auth.login(c, u, pw, now=t0)
            self.pw[u] = pw
        self.root, self.mgr = self.users["root"], self.users["manager"]

        self.rooms = {}
        for name, tags, kind in ROOMS:
            self.rooms[name] = people.create_room(c, self.mgr, name, tags, now=t0, kind=kind)
        self.lesson_rooms = [(rid, n) for n, rid in self.rooms.items() if "練團" not in n]
        self.piano_rooms = [rid for n, rid in self.rooms.items() if "鋼琴" in n]
        self.normal_rooms = [rid for n, rid in self.rooms.items() if n[0] in "ABCDE"]
        self.band_rooms = [rid for n, rid in self.rooms.items() if "練團" in n]

        self.course = {}
        for r in c.execute("SELECT c.id, i.name, c.level FROM course_types c JOIN instruments i ON i.id = c.instrument_id"):
            self.course[(r["name"], r["level"])] = r["id"]
        self.teachers = {}
        for name, spec in TEACHERS:
            ids = [self.course[(ins, lv)] for ins, *lvs in spec for lv in lvs]
            self.teachers[name] = people.create_teacher(c, self.mgr, name, ids, phone=self.phone(), now=t0)
        self.slots = lessons.slots(c)

    def staff_for(self, when):
        return self.users["staff1"] if when.hour < 15 else self.users["staff2"]

    def staff_pw(self, when):
        return self.pw["staff1" if when.hour < 15 else "staff2"]

    # ---------- 學生 ----------
    def pick_course(self):
        ins = self.rnd.choices(list(INSTRUMENT_WEIGHTS), weights=list(INSTRUMENT_WEIGHTS.values()))[0]
        level = self.rnd.choices([1, 2, 3], weights=[55, 30, 15])[0]
        return ins, level

    def find_pattern(self, course_id, ins, avoid_wd_slot=()):
        """幫學生找固定的每週時段：老師、教室都空著。"""
        teachers = [t["id"] for t in people.teachers_for_course(self.conn, course_id)]
        rooms = self.piano_rooms if ins == "鋼琴" else self.normal_rooms + self.piano_rooms[:1]
        for _ in range(300):
            wd = self.rnd.choices(range(7), weights=[10, 10, 10, 10, 12, 16, 12])[0]
            # 平日多在下午晚上，週末全天
            slot = self.rnd.choice(self.slots[4:] if wd < 5 else self.slots)
            if (wd, slot) in avoid_wd_slot:
                continue
            tid = self.rnd.choice(teachers)
            if (tid, wd, slot) in self.pattern_teacher:
                continue
            free = [r for r in rooms if (r, wd, slot) not in self.pattern_room]
            if not free:
                continue
            rid = self.rnd.choice(free)
            self.pattern_teacher.add((tid, wd, slot))
            self.pattern_room.add((rid, wd, slot))
            return tid, rid, wd, slot
        return None

    def birthday(self):
        age = self.rnd.choices([self.rnd.randint(6, 12), self.rnd.randint(13, 18), self.rnd.randint(19, 55)],
                               weights=[45, 30, 25])[0]
        return date(self.now.year - age, self.rnd.randint(1, 12), self.rnd.randint(1, 28))

    def new_student(self, scenario, when, staff=None):
        b = self.birthday()
        minor = (self.now.date() - b).days < 18 * 365
        return people.create_student(
            self.conn, staff or self.staff_for(when), self.name(), b.isoformat(), self.phone(),
            contact="LINE：" + self.rnd.choice(["已加好友", "未加"]),
            guardian=(self.rnd.choice(SURNAMES) + self.rnd.choice(["媽媽", "爸爸"])) if minor else "",
            note=f"模擬情境：{scenario}", now=when)

    def plan_students(self):
        # 在學學生：情境輪流分配
        for i in range(N_ACTIVE):
            sc = ACTIVE_SCENARIOS[i % len(ACTIVE_SCENARIOS)]
            ins, level = self.pick_course()
            cid = self.course[(ins, level)]
            pat = self.find_pattern(cid, ins)
            if pat is None:
                continue
            if sc == "本月新生":
                join = self.now.date() - timedelta(days=self.rnd.randint(3, 20))
            else:
                join = self.start
            periods = {"一次繳 6 期的長期學生": 6, "堂數用完、尚未續繳（剩 0 堂）": 1,
                       "繳費過期，剩餘堂數作廢後才續繳": 1, "隔週上課，到期前還有未排的堂數": 2}.get(sc, 3)
            paid_on = join - timedelta(days=self.rnd.randint(0, 20)) if join == self.start else join
            st = {"scenario": sc, "ins": ins, "course": cid, "teacher": pat[0], "room": pat[1], "wd": pat[2],
                  "slot": pat[3], "join": join, "paid_on": paid_on, "periods": periods, "renew": sc not in (
                      "堂數用完、尚未續繳（剩 0 堂）",), "extra": None, "events_done": set()}
            if sc == "同時學兩種樂器":
                ins2 = self.rnd.choice([x for x in INSTRUMENT_WEIGHTS if x != ins])
                cid2 = self.course[(ins2, 1)]
                pat2 = self.find_pattern(cid2, ins2, avoid_wd_slot={(pat[2], pat[3])})
                if pat2:
                    st["extra"] = {"ins": ins2, "course": cid2, "teacher": pat2[0], "room": pat2[1], "wd": pat2[2],
                                   "slot": pat2[3]}
            self.students.append(st)

    def create_former(self, t0):
        n_former = max(0, self.n_students - len(self.students))
        total = sum(n for _, n in FORMER_SCENARIOS)
        made = 0
        for sc, n in FORMER_SCENARIOS:
            n = round(n_former * n / total)
            for _ in range(n):
                sid = self.new_student(sc, t0, self.users["staff1"])
                made += 1
                if sc == "舊生：只建檔詢問，沒有報名":
                    continue
                ins, level = self.pick_course()
                cid = self.course[(ins, level)]
                tid = self.rnd.choice(people.teachers_for_course(self.conn, cid))["id"]
                enr = people.create_enrollment(self.conn, self.users["staff1"], sid, cid, tid, now=t0)
                if sc == "舊生：繳費後沒來上課，到期作廢":
                    paid = self.start - timedelta(days=self.rnd.randint(40, 200))
                    n = self.rnd.choice([1, 1, 2])
                    payments.create_payment(self.conn, self.users["staff1"], enr, n,
                                            amount=3200 * n, paid_on=paid, now=t0, backdate_reason="舊資料移植")
                elif sc == "舊生：已刪除（搬家／不想學了）":
                    people.archive_student(self.conn, self.users["staff1"], sid,
                                           self.rnd.choice(["搬家", "不想學了", "改去別間", "課業太忙"]), now=t0)
        return made

    # ---------- 排課 ----------
    def schedule(self, st, enr, d, when, slot=None, room=None, teacher=None, makeup_of=None):
        """排一堂課；找不到可用教室時換教室再試。"""
        slot = slot or st["slot"]
        rooms = [room or st["room"]] + [r for r in (self.piano_rooms if st["ins"] == "鋼琴" else self.normal_rooms)
                                        if r != (room or st["room"])]
        for rid in rooms:
            try:
                return lessons.schedule_lesson(self.conn, self.staff_for(when), enr, d, slot, rid,
                                               teacher_id=teacher, makeup_of=makeup_of, now=when)
            except SCSError as e:
                msg = str(getattr(e, "reasons", e))
                if "教室" not in msg:
                    return None
        return None

    def pay(self, st, enr, periods, paid_on, when):
        return payments.create_payment(self.conn, self.staff_for(when), enr, periods, amount=3200 * periods,
                                       paid_on=paid_on, now=when,
                                       backdate_reason="家長先轉帳，今天補登" if paid_on < when.date() else None)

    def rolling_schedule(self, d, when):
        """每天早上：把兩週後那一天的固定課排好（沒堂數就續繳或停排）。"""
        target = d + timedelta(days=HORIZON_DAYS)
        for st in self.students:
            if "enr" not in st or st.get("quit"):
                continue
            for key, spec in (("enr", st), ("enr2", st.get("extra"))):
                if spec is None or key not in st or target.weekday() != spec["wd"]:
                    continue
                self.schedule_one(st, st[key], spec, target, when)

    def schedule_one(self, st, enr, spec, target, when):
        sc = st["scenario"]
        if sc == "隔週上課，到期前還有未排的堂數" and (target.isocalendar()[1] % 2):
            return
        if sc == "繳費過期，剩餘堂數作廢後才續繳" and "renewed" not in st["events_done"] \
                and target < st["paid_on"] + timedelta(days=45) and (target.isocalendar()[1] % 2):
            return
        lid = self.schedule(dict(st, **{k: spec[k] for k in ("ins", "slot", "room")}), enr, target, when)
        if lid is None and st["renew"]:
            if sc == "繳費過期，剩餘堂數作廢後才續繳" and target < st["paid_on"] + timedelta(days=45):
                return
            if sc == "繳費過期，剩餘堂數作廢後才續繳":
                st["events_done"].add("renewed")
            self.pay(st, enr, self.rnd.choice([1, 2, 3]), when.date(), when)
            self.schedule(dict(st, **{k: spec[k] for k in ("ins", "slot", "room")}), enr, target, when)

    def enroll(self, st, when):
        sid = self.new_student(st["scenario"], when)
        st["sid"] = sid
        st["enr"] = people.create_enrollment(self.conn, self.staff_for(when), sid, st["course"], st["teacher"],
                                             now=when)
        self.pay(st, st["enr"], st["periods"], st["paid_on"], when)
        if st["extra"]:
            ex = st["extra"]
            st["enr2"] = people.create_enrollment(self.conn, self.staff_for(when), sid, ex["course"], ex["teacher"],
                                                  now=when)
            self.pay(st, st["enr2"], 2, st["join"], when)
        # 先排好到兩週後為止的課
        d = when.date()
        while d <= when.date() + timedelta(days=HORIZON_DAYS):
            for key, spec in (("enr", st), ("enr2", st.get("extra"))):
                if spec and key in st and d.weekday() == spec["wd"] and d >= when.date():
                    if d > when.date() or at(d, spec["slot"]) > when:
                        self.schedule_one(st, st[key], spec, d, when)
            d += timedelta(days=1)

    def free_slot_for(self, st, enr, near, until, when):
        """幫請假的課找調課時段：同一位老師、期限內、老師和教室都有空。"""
        for k in range(1, 12):
            d = near + timedelta(days=k)
            if d > until:
                break
            for slot in self.rnd.sample(self.slots[3:], 4):
                if at(d, slot) <= when or (st["teacher"], d.weekday(), slot) in self.pattern_teacher:
                    continue
                for rid in (self.piano_rooms if st["ins"] == "鋼琴" else self.normal_rooms):
                    if (rid, d.weekday(), slot) in self.pattern_room:
                        continue
                    if not lessons.find_conflicts(self.conn, enr, d, slot, rid):
                        return d, slot, rid
        return None

    # ---------- 每天 ----------
    def lessons_on(self, d):
        return self.conn.execute(
            "SELECT l.*, e.student_id FROM lessons l JOIN enrollments e ON e.id = l.enrollment_id "
            "WHERE l.lesson_date = ? AND l.status = 'scheduled' ORDER BY l.start_time", (d.isoformat(),)).fetchall()

    def student_of(self, sid):
        return self.by_sid.get(sid)

    def morning(self, d):
        when = at(d, "09:00")
        payments.log_expired_payments(self.conn, when)
        for st in self.students:
            if "sid" not in st and st["join"] == d:
                self.enroll(st, when)
        self.rolling_schedule(d, when)
        self.by_sid = {st["sid"]: st for st in self.students if "sid" in st}
        self.scenario_events(d)
        self.book_rentals(d)
        self.handover(d)

    def first_future_lesson(self, st, d, min_days=1, max_days=10):
        r = self.conn.execute(
            "SELECT l.* FROM lessons l WHERE l.enrollment_id = ? AND l.status = 'scheduled' AND l.lesson_date "
            "BETWEEN ? AND ? ORDER BY l.lesson_date LIMIT 1",
            (st["enr"], (d + timedelta(days=min_days)).isoformat(), (d + timedelta(days=max_days)).isoformat())
        ).fetchone()
        return r

    def scenario_events(self, d):
        """依情境在適當的日子做一次性的事件（請假、老師請假、取消、換老師、退班）。"""
        when = at(d, "10:00")
        staff = self.staff_for(when)
        for st in self.students:
            if "sid" not in st or st.get("quit"):
                continue
            sc, done = st["scenario"], st["events_done"]
            trigger = (d - self.start).days >= 10 + (st["sid"] % 25)
            if not trigger or "main" in done:
                continue
            les = self.first_future_lesson(st, d, 2, 9)
            if les is None:
                continue
            try:
                if sc.startswith("事先請假"):
                    leave.request_leave(self.conn, staff, les["id"], "student", self.rnd.choice(["病假", "事假"]),
                                        self.rnd.choice(["電話", "LINE"]), self.rnd.choice(
                                            ["感冒發燒", "學校段考", "家庭旅遊", "要補習"]), now=when)
                    if sc == "事先請假，已安排調課":
                        until = payments.balance(self.conn, les["payment_id"], d).valid_until
                        found = self.free_slot_for(st, st["enr"], clock.parse_date(les["lesson_date"]), until, when)
                        if found:
                            lessons.schedule_lesson(self.conn, staff, st["enr"], found[0], found[1], found[2],
                                                    makeup_of=les["id"], now=when, reason="學生請假，補上這堂課")
                    done.add("main")
                elif sc.startswith("老師請假"):
                    leave.request_leave(self.conn, staff, les["id"], "teacher", "事假", "LINE",
                                        "老師演出", now=when)
                    until = payments.balance(self.conn, les["payment_id"], d).valid_until
                    found = self.free_slot_for(st, st["enr"], clock.parse_date(les["lesson_date"]), until, when)
                    if found:
                        lessons.schedule_lesson(self.conn, staff, st["enr"], found[0], found[1], found[2],
                                                makeup_of=les["id"], now=when, reason="老師請假，補課")
                    x = leave.request_extension(self.conn, staff, les["payment_id"], "老師請假", "補償學生 7 天", now=when)
                    if sc in ("老師請假，已補課並核准延長到期日", "老師請假，延長到期日申請被駁回"):
                        st["decide"] = (x, "已補課並核准" in sc, d + timedelta(days=1))   # 待核准的就留著
                    done.add("main")
                elif sc == "有課堂被取消":
                    lessons.cancel_lesson(self.conn, staff, les["id"], self.rnd.choice(
                        ["颱風停課", "學生家裡有事，改天補繳後再排", "教室冷氣維修"]), now=when)
                    done.add("main")
                elif sc == "中途更換老師":
                    others = [t["id"] for t in people.teachers_for_course(self.conn, st["course"])
                              if t["id"] != st["teacher"]]
                    for new_t in others:
                        if (new_t, st["wd"], st["slot"]) in self.pattern_teacher:
                            continue
                        changed = 0
                        for fut in self.conn.execute(
                                "SELECT id FROM lessons WHERE enrollment_id = ? AND status = 'scheduled' "
                                "AND lesson_date > ?", (st["enr"], d.isoformat())).fetchall():
                            try:
                                lessons.reschedule_lesson(self.conn, staff, fut["id"], teacher_id=new_t, now=when,
                                                          reason="原老師異動，改由其他老師接手")
                                changed += 1
                            except SCSError:
                                pass
                        if changed:
                            self.pattern_teacher.discard((st["teacher"], st["wd"], st["slot"]))
                            self.pattern_teacher.add((new_t, st["wd"], st["slot"]))
                            st["teacher"] = new_t
                            done.add("main")
                            break
                elif sc.startswith("休") and (d - self.start).days >= 35:
                    people.set_on_leave(self.conn, staff, st["sid"], self.rnd.choice(
                        ["出國遊學半年", "準備會考，暫停到考完", "手受傷休養"]), cancel_future=True, now=when)
                    st["quit"] = True
                    done.add("main")
                elif sc.startswith("退班") and (d - self.start).days >= 30:
                    for fut in self.conn.execute(
                            "SELECT l.id FROM lessons l JOIN enrollments e ON e.id = l.enrollment_id "
                            "WHERE e.student_id = ? AND l.status = 'scheduled' AND l.lesson_date >= ?",
                            (st["sid"], d.isoformat())).fetchall():
                        lessons.cancel_lesson(self.conn, staff, fut["id"], "學生退班", now=when)
                    people.archive_student(self.conn, staff, st["sid"], "退班（家長來電）", now=when)
                    st["quit"] = True
                    done.add("main")
            except SCSError:
                done.add("main")
            # 延長申請的核准／駁回（隔天由管理員處理）
        for st in self.students:
            dec = st.get("decide")
            if dec and dec[2] == d:
                try:
                    leave.decide_extension(self.conn, self.mgr, dec[0], dec[1], self.pw["manager"],
                                           note="已和家長確認" if dec[1] else "補課已在期限內完成，不需延長",
                                           now=at(d, "09:30"))
                except SCSError:
                    pass
                st["decide"] = None

    def lesson_time(self, d):
        """當天每堂課：依情境簽到、臨時請假、缺席。"""
        cutoff = self.now if d == self.now.date() else None
        for les in self.lessons_on(d):
            st = self.student_of(les["student_id"])
            start = at(d, les["start_time"])
            if cutoff and start + timedelta(minutes=5) > cutoff:
                continue
            sc = st["scenario"] if st else ""
            when = start + timedelta(minutes=self.rnd.randint(-10, 4))
            staff = self.staff_for(start)
            first_main = st is not None and "main" not in st["events_done"]
            if sc.startswith("臨時請假") and first_main and (d - self.start).days >= 12:
                leave.request_leave(self.conn, staff, les["id"], "student", "病假", "電話", "臨時身體不舒服",
                                    password=self.staff_pw(start), now=start + timedelta(minutes=20))
                st["events_done"].add("main")
                continue
            if sc.startswith("無故缺席") and first_main and (d - self.start).days >= 12:
                attendance.check_in(self.conn, staff, les["id"], "teacher", now=when)
                st["events_done"].add("main")
                continue          # 學生沒來 → 21:00 核對時標記缺席
            if sc.startswith("當天忘記簽到") and self.rnd.random() < 0.5:
                continue          # 21:00 核對時補簽
            roll = self.rnd.random()
            if sc.startswith("正常上課"):
                roll = 0.5        # 每次都到、雙方都簽
            if roll < 0.015:      # 一般學生偶爾也會無故缺席
                attendance.check_in(self.conn, staff, les["id"], "teacher", now=when)
                continue
            attendance.check_in(self.conn, staff, les["id"], "student", now=when)
            if roll > 0.97:       # 老師忘記簽，核對時補
                continue
            attendance.check_in(self.conn, staff, les["id"], "teacher", now=when + timedelta(minutes=2))

    def evening_review(self, d, when=None, late_reason=None):
        when = when or at(d, "21:05")
        staff = self.mgr if late_reason else self.users["staff2"]
        pw = self.pw["manager"] if late_reason else self.pw["staff2"]
        for les in self.lessons_on(d):
            checks = attendance.active_checks(self.conn, les["id"])
            st = self.student_of(les["student_id"])
            forgot = st and st["scenario"].startswith("當天忘記簽到")
            reason = "當天忘記簽到，核對時補登" if late_reason else None
            if "student" not in checks and not forgot:
                review.mark_absent(self.conn, staff, les["id"], now=when, reason="學生沒來也沒聯絡")
                continue
            for party in ("student", "teacher"):
                if party not in checks:
                    attendance.check_in(self.conn, staff, les["id"], party, late_reason=reason, now=when)
        if review.day_overview(self.conn, d):
            review.sign_review(self.conn, staff, d, pw, late_reason=late_reason, now=when + timedelta(minutes=3))
        # 通知大多已確認，最近兩天留一些待通知
        if (self.now.date() - d).days <= 2:
            return                # 最近兩天的通知留著，讓首頁有「待通知」可以看
        for n in lessons.pending_notifications(self.conn):
            lessons.mark_notified(self.conn, staff, n["id"], now=when)

    # ---------- 團室租借 ----------
    def book_rentals(self, d):
        when = at(d, "11:00")
        target = d + timedelta(days=7)
        for rid in self.band_rooms:
            for _ in range(self.rnd.choice([1, 2, 2, 3, 3, 4] if target.weekday() >= 4 else [0, 1, 1, 2, 3])):
                slot = self.rnd.choice(self.slots[3:])
                hours = self.rnd.choice([1, 2, 2, 3])
                band = self.rnd.choice(BANDS)
                try:
                    rentals.create_rental(self.conn, self.staff_for(when), rid, target, slot, hours,
                                          self.rnd.choice(SURNAMES) + self.rnd.choice(["先生", "小姐"]),
                                          self.phone(), note=f"{band}樂團", now=when)
                except SCSError:
                    pass
        # 今天的租借：少數取消；結束後勾選是否來練
        for x in rentals.rentals_between(self.conn, d, d):
            if self.rnd.random() < 0.05:
                rentals.cancel_rental(self.conn, self.staff_for(when), x["id"], "樂團成員臨時有事", now=when)

    def rental_checkins(self, d):
        for x in rentals.rentals_between(self.conn, d, d):
            start = at(d, x["start_time"])
            if d == self.now.date() and start > self.now:
                continue
            recent = (self.now.date() - d).days <= 2
            if recent and self.rnd.random() < 0.3:
                continue          # 最近兩天有些還沒確認
            came = self.rnd.random() < 0.88
            rentals.set_attended(self.conn, self.staff_for(start), x["id"], came, now=start + timedelta(minutes=15))

    # ---------- 交接事項 ----------
    NOTES = ["王小明媽媽下午會來補繳 2 期，收據已開好放在櫃台抽屜。", "鋼琴教室 2 的椅子壞了，已經報修。",
             "練團室 1 的鼓棒少一支，請晚班留意。", "週六 15:30 有新生試上課，家長姓林。",
             "印表機碳粉快沒了，明天要訂。", "林老師下週三請假，相關學生還沒全部通知完。",
             "冷氣遙控器放在鋼琴教室 1 的抽屜。", "有家長來問暑期班，已留電話在交接本。",
             "零錢不足，明天早班請先換零錢。", "練團室 2 的音箱有雜音，先貼了暫停使用。"]

    def handover(self, d):
        if (d - self.start).days % 3 == 0:
            when = at(d, self.rnd.choice(["14:50", "21:10"]))
            extra = random.Random(d.toordinal())            # 另外的亂數：不影響其他模擬資料
            cat = extra.choice([k for k, _, _ in handover.CATEGORIES])
            to = extra.choice([None, self.users["staff1"].user_id])
            nid = handover.add_note(self.conn, self.staff_for(when), self.rnd.choice(self.NOTES), cat, to, now=when)
            if (self.now.date() - d).days > 4:
                handover.set_done(self.conn, self.users["staff1"], nid, True, now=when + timedelta(hours=14))

    # ---------- 主流程 ----------
    def run(self):
        self.progress(1, "建立帳號、教室、老師…")
        self.setup()
        self.plan_students()
        t0 = at(self.start - timedelta(days=1), "10:00")
        self.progress(3, "建立舊生資料…")
        self.create_former(t0)
        days = (self.now.date() - self.start).days + 1
        pending_late = None
        for i in range(days):
            d = self.start + timedelta(days=i)
            self.progress(5 + int(90 * i / days), f"模擬 {d.isoformat()}（{i + 1}/{days} 天）…")
            self.morning(d)
            if pending_late:   # 前一天沒核對：今天早上由管理員補核對
                self.evening_review(pending_late, at(d, "09:10"), late_reason="前一天停電提早關店，隔天補核對")
                pending_late = None
            self.lesson_time(d)
            self.rental_checkins(d)
            if d == self.now.date():
                break                         # 今天留給使用者自己簽到、21:00 核對
            if d == self.skip_review_day:
                pending_late = d
                continue
            self.evening_review(d)
        self.progress(97, "整理中…")
        self.stats = {
            "students": self.conn.execute("SELECT COUNT(*) FROM students").fetchone()[0],
            "teachers": self.conn.execute("SELECT COUNT(*) FROM teachers").fetchone()[0],
            "lessons": self.conn.execute("SELECT COUNT(*) FROM lessons").fetchone()[0],
            "rentals": self.conn.execute("SELECT COUNT(*) FROM rentals").fetchone()[0],
            "audit_logs": self.conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0],
        }
        return self.stats


def generate(path, now=None, seed=7, progress=None, license_from=None, n_students=1000):
    """產生模擬資料庫（會先刪掉舊的模擬檔）。license_from：正式資料庫路徑，若有授權就複製過來讓模擬資料可寫入。"""
    path = Path(path)
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(path) + suffix)
        if p.exists():
            p.unlink()
    now = now or clock.now()
    conn = db.connect(path)
    conn.execute("PRAGMA synchronous = OFF")
    try:
        with _skip_read_only_guard():
            stats = Simulator(conn, now, seed, progress, n_students).run()
        if license_from and Path(license_from).exists():
            import sqlite3
            src = sqlite3.connect(f"file:{license_from}?mode=ro", uri=True)
            for key in ("license_key", "store_name", "crl_blob", "crl_last_success"):
                row = src.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
                if row:
                    db.set_setting(conn, key, row[0])
            src.close()
        conn.execute("PRAGMA synchronous = FULL")
        if progress:
            progress(100, "完成")
        return stats
    finally:
        conn.close()
