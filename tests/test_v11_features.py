"""v1.1.0：授權金鑰、開發者備援帳號、體驗課、資料移植。"""
from datetime import date, datetime, timedelta

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import scs.license as lic
from scs import audit, auth, keycode, support
from scs.errors import AuthError, PermissionDenied, ValidationError
from scs.reports import data, render
from scs.services import payments
from tests.helpers import ADMIN_PW, STAFF_PW, T0, Base, make_key

ME = "abcd1234abcd1234"


class TestKeyFormat(Base):
    def test_roundtrip_and_typo_tolerance(self):
        k = make_key(self.key, 42, ME)
        self.assertTrue(all(len(g) == 5 for g in k.split("-")[:-1]))
        messy = "  " + k.lower().replace("-", " ") + "\n"
        self.assertEqual(keycode.license_id(keycode.verify(lic.PUBLIC_KEY_B64, messy, keycode.LICENSE, ME)), "K-000042")
        self.assertIsNone(keycode.verify(lic.PUBLIC_KEY_B64, k, keycode.LICENSE, "ffff0000ffff0000"))
        with self.assertRaises(keycode.KeyFormatError):
            keycode.parse(k[:-3])
        with self.assertRaises(keycode.KeyFormatError):
            keycode.parse(k.replace(k[6], "0", 1) if k[6] != "0" else k.replace(k[6], "1", 1))

    def test_license_key_and_support_key_not_interchangeable(self):
        s, _ = support.new_key(self.key, ME, now=T0)
        with self.assertRaisesRegex(ValidationError, "備援金鑰"):
            lic.import_license_key(self.conn, self.admin, s, now=T0, this_machine=ME)
        with self.assertRaisesRegex(AuthError, "授權金鑰"):
            support.unlock(self.conn, make_key(self.key, 1, ME), now=T0, this_machine=ME)

    def test_key_license_is_perpetual_and_survives_restart(self):
        st = lic.check(self.conn, datetime(2045, 1, 1, 9, 0))
        self.assertTrue(st.ok)
        self.assertEqual(st.payload["license_id"], "K-000001")
        self.assertIn("永久", st.expiry_text)


class TestSupportAccount(Base):
    def skey(self, hours=24, now=T0, machine=ME, private=None):
        return support.new_key(private or self.key, machine, hours, now)[0]

    def test_unlock_once_then_change_root_username_and_password(self):
        k = self.skey()
        g = support.unlock(self.conn, k, now=T0 + timedelta(hours=1), this_machine=ME)
        with self.assertRaisesRegex(AuthError, "用過"):
            support.unlock(self.conn, k, now=T0 + timedelta(hours=1), this_machine=ME)
        rows = support.list_accounts(self.conn, g, now=T0)
        self.assertEqual(rows[0]["role"], "admin")
        support.update_account(self.conn, g, self.admin.user_id, "newboss", "brand-new-pass", now=T0)
        with self.assertRaises(AuthError):
            auth.login(self.conn, "boss", ADMIN_PW, now=T0)
        auth.login(self.conn, "newboss", "brand-new-pass", now=T0)
        summ = [r["summary"] for r in audit.monthly_summary(self.conn, 2026, 12)]
        self.assertTrue(any("開發者備援帳號登入" in x for x in summ))
        self.assertTrue(any("開發者備援帳號：最高管理員「老闆」 帳號 boss → newboss、重設密碼" in x for x in summ))

    def test_reactivates_and_unlocks_staff(self):
        auth.set_user_active(self.conn, self.admin, self.staff.user_id, False, now=T0)
        g = support.unlock(self.conn, self.skey(), now=T0, this_machine=ME)
        support.update_account(self.conn, g, self.staff.user_id, None, None, now=T0)
        auth.login(self.conn, "amy", STAFF_PW, now=T0)

    def test_rejects_wrong_machine_expired_and_forged(self):
        with self.assertRaisesRegex(AuthError, "不正確"):
            support.unlock(self.conn, self.skey(machine="ffff0000ffff0000"), now=T0, this_machine=ME)
        with self.assertRaisesRegex(AuthError, "過期"):
            support.unlock(self.conn, self.skey(hours=1), now=T0 + timedelta(hours=2), this_machine=ME)
        with self.assertRaisesRegex(AuthError, "不正確"):
            support.unlock(self.conn, self.skey(private=Ed25519PrivateKey.generate()), now=T0, this_machine=ME)
        with self.assertRaises(AuthError):
            support.list_accounts(self.conn, None)

    def test_reserved_username(self):
        with self.assertRaisesRegex(ValidationError, "保留"):
            auth.create_staff(self.conn, self.admin, "DreamON", "冒充", "password123", now=T0)
        g = support.unlock(self.conn, self.skey(), now=T0, this_machine=ME)
        with self.assertRaisesRegex(ValidationError, "保留"):
            support.update_account(self.conn, g, self.staff.user_id, "dreamon", None, now=T0)
        with self.assertRaisesRegex(ValidationError, "已經有人"):
            support.update_account(self.conn, g, self.staff.user_id, "boss", None, now=T0)
        with self.assertRaises(ValidationError):                          # 密碼太短
            support.update_account(self.conn, g, self.staff.user_id, None, "short", now=T0)


class TestTrialAndMigration(Base):
    def test_trial_one_lesson_once_per_course(self):
        pid = payments.create_trial(self.conn, self.staff, self.enr, 300, now=T0)
        b = payments.balance(self.conn, pid, T0.date())
        self.assertEqual((b.total, b.valid_until), (1, date(2026, 12, 31)))
        with self.assertRaisesRegex(ValidationError, "已經登記過體驗課"):
            payments.create_trial(self.conn, self.staff, self.enr, 300, now=T0)
        p = self.conn.execute("SELECT * FROM payments WHERE id = ?", (pid,)).fetchone()
        self.assertEqual(payments.describe(p), "體驗課")
        o = data.store_overview(self.conn, 2026, 12, now=T0)
        self.assertEqual(o["trials"], {"count": 1, "amount": 300})
        self.assertEqual(o["received"]["amount"], 3200 + 300)
        self.assertFalse([a for a in o["anomalies"] if a["id"] == pid and a["money"]])

    def test_migration_root_only_with_password(self):
        args = (self.enr, 13, "2027-02-28")
        with self.assertRaises(PermissionDenied):
            payments.create_migration(self.conn, self.staff, *args, STAFF_PW, "舊系統", now=T0)
        with self.assertRaises(AuthError):
            payments.create_migration(self.conn, self.admin, *args, "wrong", "舊系統", now=T0)
        with self.assertRaisesRegex(ValidationError, "說明"):
            payments.create_migration(self.conn, self.admin, *args, ADMIN_PW, "  ", now=T0)
        with self.assertRaisesRegex(ValidationError, "已經過了"):
            payments.create_migration(self.conn, self.admin, self.enr, 3, "2026-11-01", ADMIN_PW, "x", now=T0)
        pid = payments.create_migration(self.conn, self.admin, *args, ADMIN_PW, "舊系統 11 月剩餘", amount=10400,
                                        paid_on="2026-10-15", now=T0)
        b = payments.balance(self.conn, pid, T0.date())
        self.assertEqual((b.total, b.remaining, b.valid_until), (13, 13, date(2027, 2, 28)))
        self.assertEqual(payments.student_summary(self.conn, self.student, T0.date())["remaining"], 4 + 13)

    def test_migration_always_in_report_but_not_revenue(self):
        payments.create_migration(self.conn, self.admin, self.enr, 13, "2027-02-28", ADMIN_PW, "舊系統 11 月剩餘",
                                  amount=10400, paid_on="2026-10-15", now=T0)
        summ = [r["summary"] for r in audit.monthly_summary(self.conn, 2026, 12)]     # 最高管理員的操作也列入
        self.assertTrue(any(x.startswith("【資料移植】王小明") for x in summ))
        o = data.store_overview(self.conn, 2026, 12, now=T0)
        self.assertEqual(o["received"]["amount"], 3200)                               # 不算本月收入
        self.assertEqual(len(o["migrations"]), 1)
        self.assertEqual(o["migrations"][0]["lessons"], 13)
        self.assertFalse(o["anomalies"])                                             # 不被當成「補登」或金額怪異
        rep = data.monthly_report(self.conn, 2026, 12, now=T0)
        html = render.monthly_html(rep)
        self.assertIn("資料移植", html)
