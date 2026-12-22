import unittest
from datetime import datetime

from scs.reports import data
from scs.services import attendance, leave, lessons, people, review
from tests.helpers import STAFF_PW, T0, Base


class TestReports(Base):
    def setUp(self):
        super().setUp()
        c, s, e, r = self.conn, self.staff, self.enr, self.room_a
        self.done = lessons.schedule_lesson(c, s, e, "2026-12-01", "14:30", r, now=T0)
        self.absent = lessons.schedule_lesson(c, s, e, "2026-12-02", "14:30", r, now=T0)
        self.leave = lessons.schedule_lesson(c, s, e, "2026-12-09", "14:30", r, now=T0)
        t = datetime(2026, 12, 1, 14, 25)
        attendance.check_in(c, s, self.done, "student", now=t)
        attendance.check_in(c, s, self.done, "teacher", now=t)
        review.sign_review(c, s, "2026-12-01", STAFF_PW, now=datetime(2026, 12, 1, 21, 0))
        t2 = datetime(2026, 12, 2, 15, 40)
        attendance.check_in(c, s, self.absent, "teacher", now=t2)
        review.mark_absent(c, s, self.absent, now=t2, reason="沒來")
        review.sign_review(c, s, "2026-12-02", STAFF_PW, now=datetime(2026, 12, 2, 21, 0))
        leave.request_leave(c, s, self.leave, "teacher", "病假", "電話", "感冒", now=datetime(2026, 12, 3, 10))
        people.create_student(c, s, "新同學", "2012-05-01", now=datetime(2026, 12, 3, 11))
        self.rep = data.monthly_report(c, 2026, 12, generated_by="Amy", now=datetime(2026, 12, 3, 12))

    def test_teacher_paid_only_for_completed(self):
        self.assertEqual(self.rep["teacher_stats"]["陳老師"], {"completed": 1, "student_absent": 1, "leave": 1})

    def test_details_record_who_checked_in(self):
        d = next(x for x in self.rep["details"] if x["date"] == "2026-12-01")
        self.assertEqual(d["student_check"], ("14:25", "Amy"))
        self.assertEqual(d["status"], "已完成")

    def test_student_stats_and_leave_section(self):
        st = self.rep["student_stats"][0]
        self.assertEqual((st["completed"], st["absent"], st["leave"], st["remaining"]), (1, 1, 1, 2))
        self.assertEqual(self.rep["leaves"][0]["party"], "teacher")

    def test_summary_page_lists_events(self):
        texts = [e["summary"] for e in self.rep["summary_events"]]
        self.assertTrue(any("新增學生：新同學" in t for t in texts))
        self.assertTrue(any("老師請假" in t for t in texts))
        self.assertTrue(self.rep["audit_chain_ok"])
        self.assertEqual(self.rep["review_issues"], [])

    def test_teacher_week_grid(self):
        w = data.teacher_week(self.conn, self.teacher, "2026-12-02")
        self.assertEqual(w["days"][0], "2026-11-30")
        self.assertEqual(w["grid"]["2026-12-01"]["14:30"]["status"], "已完成")


if __name__ == "__main__":
    unittest.main()
