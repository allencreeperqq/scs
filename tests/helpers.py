import base64
import json
import unittest
from datetime import date, datetime

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import os

import scs.license as lic
import scs.license_key as license_key
from scs import auth, db

os.environ["SCS_NO_NETWORK"] = "1"      # 測試不連網路（撤銷清單下載器不啟動）
import tempfile as _tempfile
from scs import anchor as _anchor, backup_crypto as _bc, security as _security
_security._N = 2**12                     # 測試用較低的 scrypt 成本（正式 2^16），否則測試會很慢
_bc._SCRYPT = {"n": 2**10, "r": 8, "p": 1}
_anchor.STORE_FILE = str(__import__("pathlib").Path(_tempfile.mkdtemp(prefix="scs-anchor-")) / "anchors.json")
from scs.services import payments, people

T0 = datetime(2026, 12, 1, 10, 0)          # 週二 10:00
ADMIN_PW, STAFF_PW = "admin-pass-1", "staff-pass-1"


def b64u(b):
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def make_license(key, expires_on="2027-12-31", machine="*"):
    body = b64u(json.dumps({"customer": "測試教室", "machine": machine, "issued_at": "2026-11-01",
                            "expires_on": expires_on, "features": ["all"]}).encode())
    return body + "." + b64u(key.sign(body.encode()))


def make_key(key, serial=1, machine=None):
    """授權金鑰（v1.1.0）：預設發給本機。"""
    from scs import keycode
    return keycode.make(key, keycode.LICENSE, machine or lic.machine_id(), keycode.license_data(serial))


STORE = "測試音樂教室"


def make_store_key(key, name=STORE, serial=1):
    """門市授權金鑰（v1.1.1）：綁門市名稱。"""
    from scs import keycode
    return keycode.make(key, keycode.STORE, keycode.store_binding(name), keycode.license_data(serial))


class Base(unittest.TestCase):
    def setUp(self):
        self.key = Ed25519PrivateKey.generate()
        pub = self.key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        self._orig_pub = lic.PUBLIC_KEY_B64
        lic.PUBLIC_KEY_B64 = base64.b64encode(pub).decode()
        self._orig_url = license_key.REVOCATION_URL
        license_key.REVOCATION_URL = ""          # 預設不做線上撤銷／離線天數；需要時測試自己設定

        self.conn = db.connect(":memory:")
        db.set_setting(self.conn, "review_required_from", "2026-11-01")
        auth.create_admin(self.conn, "boss", "老闆", ADMIN_PW, now=T0)
        self.admin = auth.login(self.conn, "boss", ADMIN_PW, now=T0)
        lic.import_license_key(self.conn, self.admin, make_store_key(self.key), STORE, now=T0)
        auth.create_staff(self.conn, self.admin, "amy", "Amy", STAFF_PW, now=T0)
        self.staff = auth.login(self.conn, "amy", STAFF_PW, now=T0)

        self.room_a = people.create_room(self.conn, self.admin, "A 教室", "amp", now=T0)
        self.room_p = people.create_room(self.conn, self.admin, "鋼琴教室", "piano", now=T0)
        self.guitar1 = self.course("電吉他", 1)
        self.piano1 = self.course("鋼琴", 1)
        self.teacher = people.create_teacher(self.conn, self.staff, "陳老師", [self.guitar1, self.piano1], now=T0)
        self.student = people.create_student(self.conn, self.staff, "王小明", "2012-05-01", "0912345678", now=T0)
        self.enr = people.create_enrollment(self.conn, self.staff, self.student, self.guitar1, self.teacher, now=T0)
        self.pay = payments.create_payment(self.conn, self.staff, self.enr, 1, 3200, now=T0)

    def tearDown(self):
        lic.PUBLIC_KEY_B64 = self._orig_pub
        license_key.REVOCATION_URL = self._orig_url
        self.conn.close()

    def course(self, instrument, level):
        return self.conn.execute("SELECT c.id FROM course_types c JOIN instruments i ON i.id = c.instrument_id "
                                 "WHERE i.name = ? AND c.level = ?", (instrument, level)).fetchone()[0]

    def status(self, lesson_id):
        return self.conn.execute("SELECT status FROM lessons WHERE id = ?", (lesson_id,)).fetchone()[0]

    def bal(self, today=date(2026, 12, 1)):
        return payments.balance(self.conn, self.pay, today)
