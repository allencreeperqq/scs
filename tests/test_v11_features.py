"""v1.1.0：授權金鑰、開發者備援帳號、體驗課、資料移植。"""
from datetime import date, datetime, timedelta

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import scs.license as lic
from scs import audit, auth, keycode, support
from scs.errors import AuthError, PermissionDenied, ValidationError
from scs.reports import data, render
from scs.services import payments
from tests.helpers import ADMIN_PW, STAFF_PW, STORE, T0, Base, make_key, make_store_key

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
            lic.import_license_key(self.conn, self.admin, s, STORE, now=T0)
        with self.assertRaisesRegex(AuthError, "授權金鑰"):
            support.unlock(self.conn, make_store_key(self.key), now=T0, this_machine=ME)

    def test_key_license_is_perpetual_and_survives_restart(self):
        st = lic.check(self.conn, datetime(2045, 1, 1, 9, 0))
        self.assertTrue(st.ok)
        self.assertEqual(st.payload["license_id"], "K-000001")
        self.assertIn("永久", st.expiry_text)


class TestStoreKey(Base):
    """v1.1.1：授權金鑰綁門市名稱、不綁電腦。"""

    def test_store_key_any_machine_and_name_tolerance(self):
        k = make_store_key(self.key, "Allegro 音樂教室  本店", serial=7)
        for typed in ("Allegro 音樂教室 本店", "  ａｌｌｅｇｒｏ　音樂教室   本店 ", "ALLEGRO 音樂教室 本店"):
            lid, name = lic.verify_license_key(k, typed)
            self.assertEqual(lid, "K-000007")
        lic.import_license_key(self.conn, self.admin, k, "Allegro 音樂教室 本店", now=T0)
        self.assertEqual(lic.store_name(self.conn), "Allegro 音樂教室 本店")
        st = lic.check(self.conn, T0)                                       # 不綁電腦
        self.assertTrue(st.ok)
        self.assertEqual(st.payload["store_name"], "Allegro 音樂教室 本店")

    def test_wrong_name_rejected(self):
        k = make_store_key(self.key, "甲音樂教室")
        with self.assertRaisesRegex(ValidationError, "對不上"):
            lic.import_license_key(self.conn, self.admin, k, "乙音樂教室", now=T0)
        with self.assertRaisesRegex(ValidationError, "門市名稱"):
            lic.import_license_key(self.conn, self.admin, k, "  ", now=T0)
        with self.assertRaisesRegex(ValidationError, "對不上"):                  # 別人的私鑰
            lic.import_license_key(self.conn, self.admin, make_store_key(Ed25519PrivateKey.generate(), "甲音樂教室"),
                                   "甲音樂教室", now=T0)
        self.assertEqual(lic.store_name(self.conn), STORE)                    # 原本的授權不受影響
        from scs.db import set_setting
        set_setting(self.conn, "store_name", "乙音樂教室")                     # 直接竄改資料庫裡的名稱
        self.assertEqual(lic.check(self.conn, T0).state, lic.WRONG_MACHINE)

    def test_machine_key_and_store_key_not_interchangeable(self):
        from scs import keycode
        store_k = make_store_key(self.key, ME)              # 把機器碼當門市名稱也不能拿來當機器金鑰
        self.assertIsNone(keycode.verify(lic.PUBLIC_KEY_B64, store_k, keycode.LICENSE, ME))
        with self.assertRaisesRegex(ValidationError, "舊制"):              # v1.1.3：綁機器碼的金鑰停用
            lic.import_license_key(self.conn, self.admin, make_key(self.key, 2, ME), ME, now=T0)

    def test_setup_activation_and_tool(self):
        from tools.license_tool import Registry, issue_key
        import tempfile, pathlib
        reg = Registry(pathlib.Path(tempfile.mkdtemp()) / "registry.json")
        k, entry = issue_key(self.key, reg, "  新店  ", now=T0)
        self.assertEqual((entry["customer"], entry["kind"], entry["machine"]), ("新店", "store", None))
        lic.activate_license_key(self.conn, self.admin.user_id, k, "新店", now=T0)
        self.assertEqual(lic.store_name(self.conn), "新店")
        summ = [r["summary"] for r in audit.monthly_summary(self.conn, 2026, 12)]
        self.assertFalse([x for x in summ if "新店" in x])       # 最高管理員的操作不列入月報摘要（稽核紀錄有）
        self.assertTrue(self.conn.execute("SELECT 1 FROM audit_logs WHERE action = 'license.key_import' "
                                          "AND summary LIKE '%門市「新店」%'").fetchone())

    def test_store_name_on_reports(self):
        rep = data.monthly_report(self.conn, 2026, 12, now=T0)
        self.assertIn(STORE, render.monthly_html(rep))
        w = data.teacher_week(self.conn, self.teacher, T0.date(), today=T0.date())
        self.assertIn(STORE, render.week_html(w))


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
            auth.create_staff(self.conn, self.admin, "SSMC", "冒充", "password123", now=T0)
        g = support.unlock(self.conn, self.skey(), now=T0, this_machine=ME)
        with self.assertRaisesRegex(ValidationError, "保留"):
            support.update_account(self.conn, g, self.staff.user_id, "ssmc", None, now=T0)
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

    def test_migration_any_role_with_own_password(self):
        """v1.1.4：資料移植開放給所有帳號（職員也可以），但一定要輸入自己的密碼，而且列入月報。"""
        args = (self.enr, 13, "2027-02-28")
        with self.assertRaises(AuthError):
            payments.create_migration(self.conn, self.staff, *args, ADMIN_PW, "舊系統", now=T0)   # 別人的密碼不行
        sid = payments.create_migration(self.conn, self.staff, self.enr, 2, "2027-02-28", STAFF_PW, "職員移植",
                                        now=T0)
        self.assertEqual(payments.balance(self.conn, sid, T0.date()).total, 2)
        summ = [e["summary"] for e in audit.monthly_summary(self.conn, 2026, 12)]
        self.assertTrue(any("職員移植" in x for x in summ))
        payments.void_payment(self.conn, self.admin, sid, "測試", ADMIN_PW, now=T0)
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
