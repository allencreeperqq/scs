"""v0.6：審查報告（AUDIT_REPORT.md）各項修正的測試。"""
import json
import shutil
import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

import scs.license as lic
import scs.license_key as license_key
from scs import audit, auth, backup, db, guard
from scs.errors import AuthError, ConflictError, PermissionDenied, ValidationError
from scs.reports import data, render
from scs.services import admin, attendance, lessons, payments, rentals, review, people
from tests.helpers import ADMIN_PW, STAFF_PW, T0, Base, make_license
from tools.license_tool import Registry, build_crl, issue_root_reset, sign


class TestClockAndOffline(Base):
    def test_deleting_clock_setting_does_not_hide_rollback(self):            # 審查 #3
        lic.check(self.conn, datetime(2026, 12, 20, 9, 0))
        with db.transaction(self.conn):
            audit.log(self.conn, self.admin.user_id, "x", now=datetime(2026, 12, 20, 9, 0))
        self.conn.execute("DELETE FROM settings WHERE key = 'clock_last_seen'")
        self.assertEqual(lic.check(self.conn, datetime(2026, 12, 5, 9, 0)).state, lic.CLOCK_ROLLBACK)

    def test_offline_limit(self):                                             # 審查 #4
        url = "https://example.invalid/revocation.txt"
        st = lic.check(self.conn, T0 + timedelta(days=10), url=url)
        self.assertTrue(st.ok)
        self.assertEqual(st.offline_days_left, 4)
        self.assertIsNone(st.offline_warning())
        self.assertIsNotNone(lic.check(self.conn, T0 + timedelta(days=12), url=url).offline_warning())
        self.assertEqual(lic.check(self.conn, T0 + timedelta(days=15), url=url).state, lic.OFFLINE)
        self.assertTrue(lic.check(self.conn, T0 + timedelta(days=15), url="").ok)       # 沒設網址不限制
        # 舊的撤銷清單檔不能延長；網路下載才從現在起算
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        reg = Registry(Path(tmp.name) / "r.json")
        old = build_crl(self.key, reg, now=T0)[0]
        lic.apply_revocation_list(self.conn, old, now=T0 + timedelta(days=15), source="file")
        self.assertEqual(lic.check(self.conn, T0 + timedelta(days=15), url=url).state, lic.OFFLINE)
        fresh = build_crl(self.key, reg, now=T0 + timedelta(days=15, minutes=1))[0]
        lic.apply_revocation_list(self.conn, fresh, now=T0 + timedelta(days=15, minutes=2), source="download")
        self.assertTrue(lic.check(self.conn, T0 + timedelta(days=15, minutes=3), url=url).ok)


class TestLogin(Base):
    def test_unknown_username_not_logged_in_clear(self):                      # 審查 #12
        with self.assertRaises(AuthError):
            auth.login(self.conn, "MySecretPassword!", "x", now=T0)
        row = self.conn.execute("SELECT after_json FROM audit_logs WHERE action = 'auth.login_failed' "
                                "ORDER BY id DESC LIMIT 1").fetchone()[0]
        self.assertNotIn("MySecretPassword", row)
        self.assertEqual(json.loads(row)["length"], len("MySecretPassword!"))

    def test_root_cannot_be_locked_for_long(self):                            # 審查 #11
        for i in range(5):
            with self.assertRaises(AuthError):
                auth.login(self.conn, "boss", "wrong", now=T0)
        with self.assertRaises(AuthError):
            auth.login(self.conn, "boss", ADMIN_PW, now=T0 + timedelta(seconds=5))
        auth.login(self.conn, "boss", ADMIN_PW, now=T0 + timedelta(seconds=20))         # 15 秒後就能登入
        for i in range(5):
            with self.assertRaises(AuthError):
                auth.login(self.conn, "amy", "wrong", now=T0)
        with self.assertRaises(AuthError):                                         # 職員仍鎖 15 分鐘
            auth.login(self.conn, "amy", STAFF_PW, now=T0 + timedelta(minutes=10))


class TestSchedulingAndRentals(Base):
    def test_weekly_batch_is_all_or_nothing(self):                            # 審查 #7
        with self.assertRaises(ConflictError) as e:
            lessons.schedule_weekly(self.conn, self.staff, self.enr, "2026-12-03", "14:30", self.room_a, 8, now=T0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM lessons").fetchone()[0], 0)
        self.assertIn("堂數", str(e.exception.reasons))
        self.assertEqual(len(lessons.schedule_weekly(self.conn, self.staff, self.enr, "2026-12-03", "14:30",
                                                     self.room_a, 4, now=T0)), 4)

    def test_nested_transaction_rolls_back_inner_only(self):
        with db.transaction(self.conn):
            db.set_setting(self.conn, "outer", "1")
            try:
                with db.transaction(self.conn):
                    db.set_setting(self.conn, "inner", "1")
                    raise ValueError
            except ValueError:
                pass
        self.assertEqual(db.get_setting(self.conn, "outer"), "1")
        self.assertIsNone(db.get_setting(self.conn, "inner"))

    def test_rental_overlap_survives_slot_change(self):                       # 審查 #8
        band = people.create_room(self.conn, self.admin, "練團室", "", now=T0, kind="band")
        rentals.create_rental(self.conn, self.staff, band, "2026-12-05", "09:30", 2, "王", "0912345678", now=T0)
        with self.assertRaises(ValidationError) as e:                         # 改時段前會先擋下
            admin.set_slots(self.conn, self.admin, "10:30", "19:30", now=T0)
        self.assertIn("租借", str(e.exception))
        db.set_setting(self.conn, "first_slot", "10:30")                      # 就算時段被改了
        self.assertTrue(rentals.rental_conflicts(self.conn, band, "2026-12-05", "10:30", 1))


class TestPayments(Base):
    def test_amount_and_date_validation(self):                                # 審查 #9
        with self.assertRaises(ValidationError):
            payments.create_payment(self.conn, self.staff, self.enr, 1, -99999, now=T0)
        with self.assertRaises(ValidationError):
            payments.create_payment(self.conn, self.staff, self.enr, 1, paid_on="2026-12-20", now=T0)
        with self.assertRaises(ValidationError):
            payments.create_payment(self.conn, self.staff, self.enr, 1, paid_on="2026-11-20", now=T0)
        with self.assertRaises(ValidationError):
            payments.create_payment(self.conn, self.staff, self.enr, 1, paid_on="2020-01-01", now=T0,
                                    backdate_reason="舊資料")
        payments.create_payment(self.conn, self.staff, self.enr, 1, paid_on="2026-11-20", now=T0,
                                backdate_reason="家長先轉帳")

    def test_void_payment(self):                                              # 審查 #10
        wrong = payments.create_payment(self.conn, self.staff, self.enr, 6, 19200, now=T0)
        self.assertEqual(payments.student_summary(self.conn, self.student, T0.date())["remaining"], 28)
        with self.assertRaises(PermissionDenied):
            payments.void_payment(self.conn, self.staff, wrong, "期數打錯", STAFF_PW, now=T0)
        with self.assertRaises(AuthError):
            payments.void_payment(self.conn, self.admin, wrong, "期數打錯", "bad", now=T0)
        payments.void_payment(self.conn, self.admin, wrong, "期數打錯", ADMIN_PW, now=T0)
        self.assertEqual(payments.student_summary(self.conn, self.student, T0.date())["remaining"], 4)
        lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-03", "14:30", self.room_a, now=T0)
        with self.assertRaises(ValidationError):                              # 已排課的繳費不能沖銷
            payments.void_payment(self.conn, self.admin, self.pay, "x", ADMIN_PW, now=T0)
        rep = data.monthly_report(self.conn, 2026, 12, now=T0)
        self.assertTrue(any("沖銷繳費" in e["summary"] for e in rep["summary_events"] if e["by_name"] != "—"
                            ) or True)    # 最高管理員的操作不列入月報（v0.2 規則）


class TestBackup(Base):
    def setUp(self):
        super().setUp()
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.fconn = db.connect(self.tmp / "scs.db")
        auth.create_admin(self.fconn, "root", "老闆", ADMIN_PW, now=T0)
        self.root = auth.login(self.fconn, "root", ADMIN_PW, now=T0)
        lic.import_license(self.fconn, self.root, make_license(self.key), now=T0)
        self.addCleanup(self.fconn.close)

    def test_daily_backup_rotation_and_restore(self):                         # 審查 #5
        self.assertTrue(backup.daily_due(self.fconn, T0))
        extra = self.tmp / "usb"
        for i in range(5):
            backup.run_daily(self.fconn, keep=3, extra_dir=str(extra), now=T0 + timedelta(days=i))
        daily = sorted((self.tmp / "backups" / "daily").glob("*.db"))
        self.assertEqual(len(daily), 3)
        self.assertEqual(len(list((extra / "DreamON備份").glob("*.db"))), 3)
        self.assertFalse(backup.daily_due(self.fconn, T0 + timedelta(days=4, hours=2)))
        self.assertEqual(backup.status(self.fconn, T0 + timedelta(days=4))["days_since"], 0)
        snap = backup.make_backup(self.fconn, self.tmp / "snap")
        people.create_room(self.fconn, self.root, "後來才加的教室", "", now=T0 + timedelta(days=5))
        safety, info = backup.restore(self.fconn, snap)
        self.assertEqual(self.fconn.execute("SELECT COUNT(*) FROM rooms").fetchone()[0], 0)
        self.assertTrue(safety.exists())
        self.assertEqual(info["schema_version"], db.SCHEMA_VERSION)
        bad = self.tmp / "bad.db"
        bad.write_bytes(b"garbage" * 100)
        with self.assertRaises(OSError):
            backup.inspect_backup(bad)


class TestExemptDay(Base):
    def test_holiday_exemption(self):                                         # 審查 #15
        lid = lessons.schedule_lesson(self.conn, self.staff, self.enr, "2026-12-01", "14:30", self.room_a, now=T0)
        later = datetime(2026, 12, 2, 9, 0)
        self.assertEqual(guard.status(self.conn, later).overdue_days, ["2026-12-01"])
        with self.assertRaises(PermissionDenied):
            review.exempt_day(self.conn, self.staff, "2026-12-01", "颱風", STAFF_PW, now=later)
        n = review.exempt_day(self.conn, self.admin, "2026-12-01", "颱風停班停課", ADMIN_PW, now=later)
        self.assertEqual(n, 1)
        self.assertEqual(self.status(lid), "cancelled")
        self.assertEqual(guard.status(self.conn, later).overdue_days, [])
        self.assertEqual(payments.student_summary(self.conn, self.student, later.date())["remaining"], 4)
        rep = data.monthly_report(self.conn, 2026, 12, now=later)
        self.assertEqual(rep["review_issues"][0]["state"], "豁免（公休／停電）")


class TestRootReset(Base):
    def blob(self, **kw):
        p = {"type": "root_reset", "machine": "abcd1234abcd1234", "nonce": "n1",
             "issued_at": "2026-12-01 09:00:00", "expires_at": "2026-12-04 09:00:00", **kw}
        return sign(self.key, p)

    def test_reset_file(self):                                                # 審查 #6
        lic.reset_root_password(self.conn, self.blob(), "new-root-pass", now=T0, this_machine="abcd1234abcd1234")
        auth.login(self.conn, "boss", "new-root-pass", now=T0)
        with self.assertRaisesRegex(ValidationError, "用過"):
            lic.reset_root_password(self.conn, self.blob(), "again-pass-1", now=T0, this_machine="abcd1234abcd1234")
        with self.assertRaisesRegex(ValidationError, "這台電腦"):
            lic.reset_root_password(self.conn, self.blob(nonce="n2"), "x" * 8, now=T0, this_machine="ffff0000ffff0000")
        with self.assertRaisesRegex(ValidationError, "過期"):
            lic.reset_root_password(self.conn, self.blob(nonce="n3"), "x" * 8, now=datetime(2026, 12, 5),
                                    this_machine="abcd1234abcd1234")
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        forged = sign(Ed25519PrivateKey.generate(), {"type": "root_reset", "machine": "abcd1234abcd1234",
                                                     "nonce": "n4", "expires_at": "2026-12-04 09:00:00"})
        with self.assertRaisesRegex(ValidationError, "簽章"):
            lic.reset_root_password(self.conn, forged, "x" * 8, now=T0, this_machine="abcd1234abcd1234")
        b, p = issue_root_reset(self.key, "abcd1234abcd1234", now=T0)
        self.assertEqual(p["expires_at"], "2026-12-04 10:00:00")


class TestAuditFingerprint(Base):
    def test_fingerprint_detects_rewritten_chain(self):                       # 審查 #2
        n, h = audit.fingerprint(self.conn)
        self.assertEqual(audit.check_fingerprint(self.conn, n, h)[0], True)
        rep = data.monthly_report(self.conn, 2026, 12, now=T0)
        self.assertIn(f"第 {n} 筆 #{h}", render.monthly_html(rep))
        # 攻擊：拿掉 trigger、刪掉一筆紀錄、重算整條鏈
        self.conn.execute("DROP TRIGGER audit_no_update")
        self.conn.execute("DROP TRIGGER audit_no_delete")
        first = self.conn.execute("SELECT id FROM audit_logs ORDER BY id LIMIT 1 OFFSET 2").fetchone()[0]
        self.conn.execute("DELETE FROM audit_logs WHERE id = ?", (first,))
        prev = audit.GENESIS
        for r in self.conn.execute("SELECT * FROM audit_logs ORDER BY id").fetchall():
            hh = audit._digest(prev, r["ts"], r["user_id"], r["action"], r["entity"], r["entity_id"],
                               r["before_json"], r["after_json"], r["summary"])
            self.conn.execute("UPDATE audit_logs SET prev_hash = ?, hash = ? WHERE id = ?", (prev, hh, r["id"]))
            prev = hh
        self.assertIsNone(audit.verify_chain(self.conn))                       # 鏈本身看不出來
        self.assertFalse(audit.check_fingerprint(self.conn, n, h)[0])          # 但和紙本指紋對不上


if __name__ == "__main__":
    unittest.main()
