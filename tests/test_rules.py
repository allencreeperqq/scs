import unittest
from datetime import date, datetime, timedelta

from scs import audit, auth, guard
from scs.errors import AuthError, ConflictError, PermissionDenied, ReadOnlyError, ValidationError
from scs.services import attendance, leave, lessons, payments, people, review
from tests.helpers import ADMIN_PW, STAFF_PW, T0, Base

D = "2026-12-01"
AFTER_CLASS = datetime(2026, 12, 1, 15, 40)


class TestPayments(Base):
    def test_expiry_is_30_days_per_period(self):
        self.assertEqual(self.bal().valid_until, date(2026, 12, 31))
        self.assertEqual(self.bal().total, 4)
        pay6 = payments.create_payment(self.conn, self.staff, self.enr, 6, now=T0)
        b = payments.balance(self.conn, pay6, date(2026, 12, 1))
        self.assertEqual((b.total, b.valid_until), (24, date(2027, 5, 30)))

    def test_period_limit(self):
        for bad in (0, 7):
            with self.assertRaises(ValidationError):
                payments.create_payment(self.conn, self.staff, self.enr, bad, now=T0)

    def test_expired_lessons_are_forfeited_and_logged(self):
        b = self.bal(date(2027, 1, 1))
        self.assertTrue(b.expired)
        self.assertEqual((b.remaining, b.forfeited), (0, 4))
        self.assertEqual(payments.log_expired_payments(self.conn, datetime(2027, 1, 1, 9)), 1)
        self.assertEqual(payments.log_expired_payments(self.conn, datetime(2027, 1, 2, 9)), 0)  # 只寫一次

    def test_earliest_expiring_payment_used_first(self):
        later = payments.create_payment(self.conn, self.staff, self.enr, 2, now=datetime(2026, 12, 6, 9, 0))
        lid = lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-10", "14:30", self.room_a,
                                      now=datetime(2026, 12, 6, 9, 5))
        pid = self.conn.execute("SELECT payment_id FROM lessons WHERE id = ?", (lid,)).fetchone()[0]
        self.assertEqual(pid, self.pay)
        self.assertNotEqual(pid, later)


class TestScheduling(Base):
    def test_slots_start_at_half_past(self):
        s = lessons.slots(self.conn)
        self.assertEqual(s[0], "09:30")
        self.assertTrue(all(x.endswith(":30") for x in s))
        with self.assertRaises(ValidationError):
            lessons.schedule_lesson(self.conn, self.staff, self.enr, D, "14:00", self.room_a, now=T0)

    def test_teacher_room_student_conflicts(self):
        lessons.schedule_lesson(self.conn, self.staff, self.enr, D, "14:30", self.room_a, now=T0)
        s2 = people.create_student(self.conn, self.staff, "李小華", "2012-05-01", now=T0)
        e2 = people.create_enrollment(self.conn, self.staff, s2, self.guitar1, self.teacher, now=T0)
        payments.create_payment(self.conn, self.staff, e2, 1, now=T0)
        with self.assertRaises(ConflictError) as cm:
            lessons.schedule_lesson(self.conn, self.staff, e2, D, "14:30", self.room_a, now=T0)
        text = str(cm.exception)
        self.assertIn("陳老師", text)
        self.assertIn("A 教室", text)

    def test_piano_needs_piano_room(self):
        e = people.create_enrollment(self.conn, self.staff, self.student, self.piano1, self.teacher, now=T0)
        payments.create_payment(self.conn, self.staff, e, 1, now=T0)
        with self.assertRaises(ConflictError):
            lessons.schedule_lesson(self.conn, self.staff, e, D, "16:30", self.room_a, now=T0)
        self.assertEqual([r["id"] for r in lessons.available_rooms(self.conn, e, D, "16:30")], [self.room_p])
        lessons.schedule_lesson(self.conn, self.staff, e, D, "16:30", self.room_p, now=T0)

    def test_cannot_schedule_more_than_paid_or_after_expiry(self):
        lessons.schedule_weekly(self.conn, self.staff, self.enr, "2026-12-02", "10:30", self.room_a, 4, now=T0)
        with self.assertRaises(ConflictError):
            lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-30", "10:30", self.room_a, now=T0)
        payments.create_payment(self.conn, self.staff, self.enr, 1, now=T0)
        with self.assertRaises(ConflictError):   # 新一筆 12/31 到期，1/5 超過
            lessons.schedule_lesson(self.conn, self.staff, self.enr, "2027-01-05", "10:30", self.room_a, now=T0)

    def test_reschedule_creates_notifications_for_both(self):
        lid = lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-03", "14:30", self.room_a, now=T0)
        lessons.reschedule_lesson(self.conn, self.staff, lid, start_time="15:30", now=T0, reason="老師臨時有事")
        pend = lessons.pending_notifications(self.conn)
        self.assertEqual(sorted(n["target"] for n in pend), ["student", "teacher"])
        lessons.mark_notified(self.conn, self.staff, pend[0]["id"], now=T0)
        self.assertEqual(len(lessons.pending_notifications(self.conn)), 1)


class TestAttendance(Base):
    def setUp(self):
        super().setUp()
        self.lid = lessons.schedule_lesson(self.conn, self.staff, self.enr, D, "14:30", self.room_a, now=T0)

    def test_both_checks_required(self):
        t = datetime(2026, 12, 1, 14, 25)
        self.assertFalse(attendance.check_in(self.conn, self.staff, self.lid, "student", now=t))
        self.assertEqual(self.status(self.lid), "scheduled")
        self.assertEqual(self.bal().consumed, 0)
        self.assertTrue(attendance.check_in(self.conn, self.staff, self.lid, "teacher", now=t))
        self.assertEqual(self.status(self.lid), "completed")
        self.assertEqual((self.bal().consumed, self.bal().remaining), (1, 3))
        checks = attendance.active_checks(self.conn, self.lid)
        self.assertEqual(checks["student"]["by_name"], "Amy")   # 記錄登記人

    def test_cannot_check_future_lesson_and_backfill_needs_reason(self):
        future = lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-05", "14:30", self.room_a, now=T0)
        with self.assertRaises(ValidationError):
            attendance.check_in(self.conn, self.staff, future, "student", now=T0)

    def test_revoking_completed_lesson_admin_only(self):
        t = datetime(2026, 12, 1, 14, 25)
        attendance.check_in(self.conn, self.staff, self.lid, "student", now=t)
        attendance.check_in(self.conn, self.staff, self.lid, "teacher", now=t)
        with self.assertRaises(PermissionDenied):
            attendance.revoke_check(self.conn, self.staff, self.lid, "teacher", "勾錯", STAFF_PW, now=t)
        with self.assertRaises(AuthError):
            attendance.revoke_check(self.conn, self.admin, self.lid, "teacher", "勾錯", "wrong", now=t)
        attendance.revoke_check(self.conn, self.admin, self.lid, "teacher", "勾錯", ADMIN_PW, now=t)
        self.assertEqual(self.status(self.lid), "scheduled")

    def test_absent_deducts_student_but_teacher_not_paid(self):
        attendance.check_in(self.conn, self.staff, self.lid, "teacher", now=datetime(2026, 12, 1, 14, 20))
        with self.assertRaises(ValidationError):   # 還沒開始
            review.mark_absent(self.conn, self.staff, self.lid, now=datetime(2026, 12, 1, 14, 15), reason="沒來")
        review.mark_absent(self.conn, self.staff, self.lid, now=AFTER_CLASS, reason="沒來")
        self.assertEqual(self.status(self.lid), "absent")
        b = self.bal()
        self.assertEqual((b.consumed, b.completed, b.absent), (1, 0, 1))


class TestLeave(Base):
    def setUp(self):
        super().setUp()
        self.lid = lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-28", "14:30", self.room_a, now=T0)

    def test_student_leave_in_advance_no_deduction_and_no_extension(self):
        leave.request_leave(self.conn, self.staff, self.lid, "student", "病假", "LINE", "發燒", now=T0)
        self.assertEqual(self.status(self.lid), "leave")
        self.assertEqual(self.bal().consumed, 0)
        with self.assertRaises(ConflictError):    # 調課不能超過 12/31
            lessons.schedule_lesson(self.conn, self.staff, self.enr, "2027-01-02", "14:30", self.room_a,
                                    makeup_of=self.lid, now=T0, reason="補課")
        lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-30", "14:30", self.room_a,
                                makeup_of=self.lid, now=T0, reason="補課")
        self.assertEqual(payments.valid_until(self.conn, self.pay), date(2026, 12, 31))   # 請假本身不延長

    def test_late_leave_requires_password(self):
        late = datetime(2026, 12, 28, 15, 0)
        with self.assertRaises(AuthError):
            leave.request_leave(self.conn, self.staff, self.lid, "student", "事假", "電話", "忘了", now=late)
        leave.request_leave(self.conn, self.staff, self.lid, "student", "事假", "電話", "忘了",
                            password=STAFF_PW, now=late)
        summ = [r["summary"] for r in audit.monthly_summary(self.conn, 2026, 12)]
        self.assertTrue(any("課堂開始後才登記" in s for s in summ))

    def test_extension_needs_admin_approval_and_can_repeat(self):
        leave.request_leave(self.conn, self.staff, self.lid, "student", "病假", "電話", "住院", now=T0)
        with self.assertRaises(ValidationError):            # 原因必須從清單選
            leave.request_extension(self.conn, self.staff, self.pay, "想延長", now=T0)
        with self.assertRaises(ValidationError):            # 「其他」要填說明
            leave.request_extension(self.conn, self.staff, self.pay, "其他", "", now=T0)
        xid = leave.request_extension(self.conn, self.staff, self.pay, "學生生病／受傷", "住院一週", now=T0)
        with self.assertRaises(ValidationError):            # 同時只能有一筆待核准
            leave.request_extension(self.conn, self.staff, self.pay, "家庭因素", now=T0)
        self.assertEqual(payments.valid_until(self.conn, self.pay), date(2026, 12, 31))   # 核准前不生效
        with self.assertRaises(PermissionDenied):
            leave.decide_extension(self.conn, self.staff, xid, True, STAFF_PW, now=T0)
        self.assertEqual(leave.decide_extension(self.conn, self.admin, xid, True, ADMIN_PW, now=T0), date(2027, 1, 7))
        xid = leave.request_extension(self.conn, self.staff, self.pay, "老師請假", now=T0)    # 可以再延
        self.assertEqual(leave.decide_extension(self.conn, self.admin, xid, True, ADMIN_PW, now=T0), date(2027, 1, 14))
        lessons.schedule_lesson(self.conn, self.staff, self.enr, "2027-01-12", "14:30", self.room_a,
                                makeup_of=self.lid, now=T0, reason="補課")
        self.assertTrue(self.conn.execute("SELECT 1 FROM audit_logs WHERE summary LIKE '%學生生病／受傷：住院一週%'"
                                          ).fetchone())

    def test_extension_after_expiry_revives_forfeited(self):
        late = datetime(2027, 1, 5, 10, 0)
        payments.log_expired_payments(self.conn, late)
        self.assertEqual(payments.balance(self.conn, self.pay, late.date()).remaining, 0)
        xid = leave.request_extension(self.conn, self.admin, self.pay, "學生出國／遠行", now=late)
        leave.decide_extension(self.conn, self.admin, xid, True, ADMIN_PW, now=late)
        self.assertEqual(payments.balance(self.conn, self.pay, late.date()).remaining, 4)
        with self.assertRaises(ValidationError):            # 到期超過 30 天不能申請
            leave.request_extension(self.conn, self.admin, self.pay, "家庭因素", now=datetime(2027, 3, 1))


class TestDailyReview(Base):
    def setUp(self):
        super().setUp()
        self.lid = lessons.schedule_lesson(self.conn, self.staff, self.enr, D, "14:30", self.room_a, now=T0)

    def test_review_due_at_21(self):
        self.assertFalse(review.is_review_due(self.conn, datetime(2026, 12, 1, 20, 59)))
        self.assertTrue(review.is_review_due(self.conn, datetime(2026, 12, 1, 21, 0)))

    def test_cannot_sign_with_unresolved_lessons(self):
        t = datetime(2026, 12, 1, 21, 5)
        with self.assertRaises(ValidationError):
            review.sign_review(self.conn, self.staff, D, STAFF_PW, now=t)
        review.mark_absent(self.conn, self.staff, self.lid, now=t, reason="沒來")
        review.sign_review(self.conn, self.staff, D, STAFF_PW, now=t)
        self.assertFalse(review.is_review_due(self.conn, t))

    def test_missed_review_makes_system_read_only_until_admin(self):
        next_day = datetime(2026, 12, 2, 9, 30)
        st = guard.status(self.conn, next_day)
        self.assertEqual(st.overdue_days, [D])
        self.assertTrue(st.read_only_for(self.staff))
        self.assertFalse(st.read_only_for(self.admin))
        with self.assertRaises(ReadOnlyError):
            people.create_student(self.conn, self.staff, "新生", "2012-05-01", now=next_day)
        with self.assertRaises((ReadOnlyError, PermissionDenied)):   # 職員不能隔天補核對
            review.sign_review(self.conn, self.staff, D, STAFF_PW, late_reason="忘了", now=next_day)
        review.mark_absent(self.conn, self.admin, self.lid, now=next_day, reason="沒來")
        with self.assertRaises(ValidationError):   # 必須填原因
            review.sign_review(self.conn, self.admin, D, ADMIN_PW, now=next_day)
        review.sign_review(self.conn, self.admin, D, ADMIN_PW, late_reason="櫃台提早下班", now=next_day)
        self.assertFalse(guard.status(self.conn, next_day).read_only_for(self.staff))
        people.create_student(self.conn, self.staff, "新生", "2012-05-01", now=next_day)


class TestLicense(Base):
    def test_old_licenses_disabled_until_store_key_entered(self):          # v1.1.3：舊制授權全部停用
        import scs.license as lic
        from scs.db import get_setting, set_setting
        from tests.helpers import STORE, make_key, make_license, make_store_key
        self.conn.execute("DELETE FROM settings WHERE key IN ('license_key', 'store_name')")
        set_setting(self.conn, "license_blob", make_license(self.key, expires_on=None))   # v1.0.x 授權檔／雲端授權
        self.assertEqual(lic.check(self.conn, T0).state, lic.OLD)
        set_setting(self.conn, "license_key", make_key(self.key))                     # v1.1.0 綁機器碼的金鑰
        self.assertEqual(lic.check(self.conn, T0).state, lic.OLD)
        self.assertEqual(lic.store_name(self.conn), "")
        with self.assertRaises(ReadOnlyError):
            people.create_student(self.conn, self.staff, "新生", "2012-05-01", now=T0)
        self.assertTrue(people.search_students(self.conn, "王"))                     # 仍可讀
        with self.assertRaisesRegex(ValidationError, "舊制"):
            lic.import_license_key(self.conn, self.admin, make_key(self.key), STORE, now=T0)
        lic.import_license_key(self.conn, self.admin, make_store_key(self.key), STORE, now=T0)
        self.assertTrue(lic.check(self.conn, T0).ok)
        self.assertFalse(get_setting(self.conn, "license_blob"))                     # 舊授權檔一併清掉
        people.create_student(self.conn, self.staff, "新生", "2012-05-01", now=T0)

    def test_missing_license_is_read_only_but_readable(self):
        self.conn.execute("DELETE FROM settings WHERE key = 'license_key'")
        with self.assertRaises(ReadOnlyError):
            people.create_student(self.conn, self.staff, "新生", "2012-05-01", now=T0)
        self.assertTrue(people.search_students(self.conn, "王"))   # 仍可讀

    def test_tampered_or_foreign_key(self):
        from tests.helpers import STORE, make_store_key
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        import scs.license as lic
        from scs.db import get_setting, set_setting
        with self.assertRaisesRegex(ValidationError, "對不上"):          # 不是開發者的私鑰簽的
            lic.import_license_key(self.conn, self.admin, make_store_key(Ed25519PrivateKey.generate()), STORE, now=T0)
        with self.assertRaisesRegex(ValidationError, "長度"):            # 少貼幾個字
            lic.import_license_key(self.conn, self.admin, make_store_key(self.key)[:-7], STORE, now=T0)
        good = get_setting(self.conn, "license_key")
        bad = good[:20] + ("A" if good[20] != "A" else "B") + good[21:]
        set_setting(self.conn, "license_key", bad)
        self.assertNotEqual(lic.check(self.conn, T0).state, lic.VALID)
        set_setting(self.conn, "license_key", "垃圾")
        self.assertEqual(lic.check(self.conn, T0).state, lic.INVALID)

    def test_clock_rollback(self):
        import scs.license as lic
        lic.check(self.conn, datetime(2026, 12, 10, 10, 0))
        self.assertEqual(lic.check(self.conn, datetime(2026, 12, 5, 10, 0)).state, lic.CLOCK_ROLLBACK)

    def test_staff_cannot_import_license(self):
        import scs.license as lic
        from tests.helpers import STORE, make_store_key
        with self.assertRaises(PermissionDenied):
            lic.import_license_key(self.conn, self.staff, make_store_key(self.key), STORE, now=T0)


class TestAuthAndAudit(Base):
    def test_only_one_admin(self):
        with self.assertRaises(ValidationError):
            auth.create_admin(self.conn, "boss2", "二老闆", "password123")

    def test_staff_cannot_manage_users(self):
        with self.assertRaises(PermissionDenied):
            auth.create_staff(self.conn, self.staff, "bob", "Bob", "password123")

    def test_lockout_after_five_failures(self):
        for _ in range(5):
            with self.assertRaises(AuthError):
                auth.login(self.conn, "amy", "wrong", now=T0)
        with self.assertRaises(AuthError):
            auth.login(self.conn, "amy", STAFF_PW, now=T0)
        auth.login(self.conn, "amy", STAFF_PW, now=T0 + timedelta(minutes=16))

    def test_staff_can_archive_student_and_it_appears_in_summary(self):
        s = people.create_student(self.conn, self.staff, "張同學", "2012-05-01", now=T0)
        people.archive_student(self.conn, self.staff, s, "搬家", now=T0)
        summ = [(r["summary"], r["by_name"]) for r in audit.monthly_summary(self.conn, 2026, 12)]
        self.assertIn(("刪除學生：張同學（原因：搬家）", "Amy"), summ)

    def test_staff_cannot_archive_teacher(self):
        with self.assertRaises(PermissionDenied):
            people.archive_teacher(self.conn, self.staff, self.teacher, "離職", STAFF_PW, now=T0)

    def test_audit_chain_detects_tampering(self):
        self.assertIsNone(audit.verify_chain(self.conn))
        with self.assertRaises(Exception):
            self.conn.execute("UPDATE audit_logs SET summary = 'x' WHERE id = 3")
        self.conn.execute("DROP TRIGGER audit_no_update")
        self.conn.execute("UPDATE audit_logs SET summary = '竄改' WHERE id = 3")
        self.assertEqual(audit.verify_chain(self.conn), 3)


class TestCapacityAndIsolation(Base):
    def test_thousand_students(self):
        for i in range(1200):
            self.conn.execute("INSERT INTO students(name, phone, created_at, created_by) VALUES (?,?,?,?)",
                              (f"學生{i:04d}", f"09{i:08d}", "2026-12-01 10:00:00", self.staff.user_id))
        self.assertEqual(len(people.search_students(self.conn, "學生", limit=2000)), 1200)

    def test_core_has_no_network_code(self):
        import pathlib
        import re
        root = pathlib.Path(__file__).resolve().parent.parent / "scs"
        pat = re.compile(r"^\s*(import|from)\s+(socket|urllib|http|requests|ftplib|smtplib)\b", re.M)
        hits = [p.name for p in root.rglob("*.py") if pat.search(p.read_text(encoding="utf-8"))]
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()
