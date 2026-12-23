"""報名資料的編輯、刪除，以及退款申請（v1.1.8）。

- 還沒繳費的報名：任何帳號都可以直接編輯（課程、老師）或刪除
- 已經繳費的報名：只能改老師；要刪除必須申請退款、填寫原因，由最高管理員核准（和延長申請一樣在首頁處理）
- 退款以「一筆繳費」為單位。核准後：
  ・這筆繳費剩下的堂數不能再用（已經上過的堂數與紀錄保留）
  ・用這筆繳費排好、還沒上的課一併取消，並列入待通知
  ・申請時選了「一併刪除報名」的，報名也一起刪除（保留紀錄，只是不再列出）
  ・原本的收款不更動；退款金額列在核准當月的月報
"""
from .. import audit, clock
from ..auth import reauthenticate
from ..db import transaction
from ..errors import ValidationError
from . import payments
from ._base import begin, need, row_or_error
from .lessons import _notify_both, lesson_start
from .people import course_label

REFUND_REASONS = ("報名錯誤／重複報名", "學生不再上課", "身體因素", "搬家／轉學", "對課程或老師不滿意", "其他")
STATUS_LABELS = {"pending": "待核准", "approved": "已核准", "rejected": "已駁回"}
LIVE = "voided_at IS NULL AND refunded_at IS NULL"          # 還有效的繳費（沒沖銷、沒退款）


def _enrollment(conn, enrollment_id):
    return row_or_error(conn, "SELECT e.*, s.name AS student, t.name AS teacher FROM enrollments e "
                        "JOIN students s ON s.id = e.student_id JOIN teachers t ON t.id = e.teacher_id "
                        "WHERE e.id = ? AND e.is_active = 1", (enrollment_id,), "找不到報名資料（可能已經刪除）")


def is_paid(conn, enrollment_id):
    """有沒有有效的繳費（沖銷、已退款的不算；體驗課與資料移植也算）。"""
    return conn.execute(f"SELECT 1 FROM payments WHERE enrollment_id = ? AND {LIVE}",
                        (enrollment_id,)).fetchone() is not None


def update_enrollment(conn, session, enrollment_id, course_type_id, teacher_id, now=None):
    """改課程或老師。已繳費的只能改老師（課程影響金額，要改課程請申請退款後重新報名）。

    已經排好的課不會跟著換老師（要到日曆逐堂調整）。回傳還沒上的已排堂數；沒有變動回傳 None。
    """
    now = begin(conn, session, "student_update", now)
    with transaction(conn):
        en = _enrollment(conn, enrollment_id)
        if (course_type_id, teacher_id) == (en["course_type_id"], en["teacher_id"]):
            return None
        if course_type_id != en["course_type_id"] and is_paid(conn, enrollment_id):
            raise ValidationError("這個報名已經繳費，不能改課程，只能改老師；要換課程請先申請退款，再重新報名")
        t = row_or_error(conn, "SELECT name FROM teachers WHERE id = ? AND archived_at IS NULL",
                         (teacher_id,), "找不到老師")
        new_course = course_label(conn, course_type_id)
        if not conn.execute("SELECT 1 FROM teacher_courses WHERE teacher_id = ? AND course_type_id = ?",
                            (teacher_id, course_type_id)).fetchone():
            raise ValidationError(f"{t['name']} 沒有教授 {new_course}")
        old = f"{course_label(conn, en['course_type_id'])}・{en['teacher']}"
        conn.execute("UPDATE enrollments SET course_type_id = ?, teacher_id = ? WHERE id = ?",
                     (course_type_id, teacher_id, enrollment_id))
        audit.log(conn, session.user_id, "enrollment.update", "enrollment", enrollment_id,
                  before={"course": en["course_type_id"], "teacher": en["teacher_id"]},
                  after={"course": course_type_id, "teacher": teacher_id},
                  summary=f"修改報名：{en['student']} {old} → {new_course}・{t['name']}", now=now)
        return conn.execute("SELECT COUNT(*) FROM lessons WHERE enrollment_id = ? AND status = 'scheduled' "
                            "AND lesson_date >= ?", (enrollment_id, now.date().isoformat())).fetchone()[0]


def _close(conn, enrollment_id):
    conn.execute("UPDATE enrollments SET is_active = 0 WHERE id = ?", (enrollment_id,))


def delete_enrollment(conn, session, enrollment_id, now=None):
    """刪除還沒繳費的報名（例如不小心報名錯了）。已繳費的要走退款申請。"""
    now = begin(conn, session, "student_update", now)
    with transaction(conn):
        en = _enrollment(conn, enrollment_id)
        if is_paid(conn, enrollment_id):
            raise ValidationError("這個報名已經繳費，不能直接刪除；請申請退款，由最高管理員核准")
        _close(conn, enrollment_id)
        audit.log(conn, session.user_id, "enrollment.delete", "enrollment", enrollment_id,
                  before={"course": en["course_type_id"], "teacher": en["teacher_id"]},
                  summary=f"刪除報名（未繳費）：{en['student']} {course_label(conn, en['course_type_id'])}"
                          f"・{en['teacher']}", now=now)


# ---------- 退款申請 ----------

def _payment(conn, payment_id):
    return row_or_error(conn, "SELECT p.*, e.course_type_id, e.is_active, s.name AS student FROM payments p "
                        "JOIN enrollments e ON e.id = p.enrollment_id JOIN students s ON s.id = e.student_id "
                        "WHERE p.id = ?", (payment_id,), "找不到繳費紀錄")


def suggested_refund(conn, payment_id, today):
    """建議退款金額：依還沒用掉的堂數比例（已完成與缺席扣堂都算用掉）。"""
    p = _payment(conn, payment_id)
    b = payments.balance(conn, payment_id, today)
    return round(p["amount"] * max(0, b.total - b.consumed) / b.total) if b.total else 0


def _others_in_use(conn, p, today):
    """同一個報名的其他繳費，還有堂數可以用的筆數（有的話不能一併刪除報名）。"""
    return sum(1 for _, b in payments.balances(conn, today, "p.enrollment_id = ? AND p.id != ? AND p.voided_at IS NULL",
                                               (p["enrollment_id"], p["id"])) if b.remaining > 0)


def _split_lessons(conn, payment_id, now):
    """這筆繳費還沒處理的課 → (還沒上的, 時間已到或已經有人簽到、必須先處理的)。"""
    future, stuck = [], []
    for r in conn.execute("SELECT l.*, EXISTS(SELECT 1 FROM attendance a WHERE a.lesson_id = l.id "
                          "AND a.revoked_at IS NULL) AS checked FROM lessons l "
                          "WHERE l.payment_id = ? AND l.status = 'scheduled' ORDER BY l.lesson_date", (payment_id,)):
        (stuck if r["checked"] or lesson_start(r) <= now else future).append(r)
    return future, stuck


def future_lessons(conn, payment_id, now=None):
    return len(_split_lessons(conn, payment_id, now or clock.now())[0])


def request_refund(conn, session, payment_id, category, detail="", amount=0, close_enrollment=True, now=None):
    """申請退款：選擇原因（選「其他」必須填寫說明）與金額，等最高管理員核准；核准前一切照舊。"""
    now = begin(conn, session, "refund_request", now)
    if category not in REFUND_REASONS:
        raise ValidationError(f"請選擇退款原因：{'、'.join(REFUND_REASONS)}")
    detail = (detail or "").strip()
    if category == "其他":
        need(detail, "原因選「其他」時，請填寫說明")
    reason = category + (f"：{detail}" if detail else "")
    with transaction(conn):
        p = _payment(conn, payment_id)
        if p["voided_at"]:
            raise ValidationError("這筆繳費已經沖銷，不需要退款")
        if p["refunded_at"]:
            raise ValidationError("這筆繳費已經退款過了")
        if not isinstance(amount, int) or not 0 <= amount <= p["amount"]:
            raise ValidationError(f"退款金額必須在 0 到 NT${p['amount']:,} 之間（不能超過當初繳的金額）")
        if conn.execute("SELECT 1 FROM refund_requests WHERE payment_id = ? AND status = 'pending'",
                        (payment_id,)).fetchone():
            raise ValidationError("這筆繳費已經有一筆退款申請在等待核准")
        if close_enrollment and _others_in_use(conn, p, now.date()):
            raise ValidationError("這個課程還有其他繳費的堂數沒用完，不能一併刪除報名；"
                                  "請取消勾選「一併刪除報名」，或先處理其他繳費")
        cur = conn.execute("INSERT INTO refund_requests(payment_id, amount, reason, close_enrollment, requested_by, "
                           "requested_at) VALUES (?,?,?,?,?,?)",
                           (payment_id, amount, reason, int(bool(close_enrollment)), session.user_id, clock.ts(now)))
        audit.log(conn, session.user_id, "refund.request", "payment", payment_id,
                  after={"amount": amount, "reason": reason, "close_enrollment": bool(close_enrollment)},
                  summary=f"申請退款：{p['student']} {course_label(conn, p['course_type_id'])}"
                          f"（{p['paid_on']} {payments.describe(p)}）NT${amount:,}（原因：{reason}）", now=now)
        return cur.lastrowid


def pending_refunds(conn):
    return conn.execute(
        "SELECT x.*, s.name AS student, e.course_type_id, p.amount AS paid_amount, p.paid_on, "
        "u.display_name AS requested_by_name FROM refund_requests x JOIN payments p ON p.id = x.payment_id "
        "JOIN enrollments e ON e.id = p.enrollment_id JOIN students s ON s.id = e.student_id "
        "JOIN users u ON u.id = x.requested_by WHERE x.status = 'pending' ORDER BY x.id").fetchall()


def decide_refunds(conn, session, refund_ids, approve, password, note="", now=None):
    """核准／駁回退款：只有最高管理員，重新輸入密碼。任何一筆失敗，整批都不寫入。"""
    now = begin(conn, session, "refund_decide", now)
    ids = list(dict.fromkeys(refund_ids))
    if not ids:
        raise ValidationError("請先勾選要處理的申請")
    reauthenticate(conn, session, password)
    with transaction(conn):
        for rid in ids:
            _decide(conn, session, rid, approve, note, now)
    return len(ids)


def _decide(conn, session, refund_id, approve, note, now):
    x = row_or_error(conn, "SELECT * FROM refund_requests WHERE id = ? AND status = 'pending'", (refund_id,),
                     "找不到待核准的退款申請（可能已經處理過了）")
    p = _payment(conn, x["payment_id"])
    what = f"{p['student']} {course_label(conn, p['course_type_id'])}（{p['paid_on']} {payments.describe(p)}）"
    cancelled = []
    if approve:
        if p["voided_at"] or p["refunded_at"]:
            raise ValidationError(f"{what}：這筆繳費已經沖銷或退款過了，請駁回這筆申請")
        future, stuck = _split_lessons(conn, p["id"], now)
        if stuck:
            raise ValidationError(f"{what}：還有 {len(stuck)} 堂時間已到或已有人簽到的課還沒處理完"
                                f"（{'、'.join(r['lesson_date'] for r in stuck[:5])}），請先完成簽到或標記缺席再核准")
        if x["close_enrollment"] and _others_in_use(conn, p, now.date()):
            raise ValidationError(f"{what}：這個課程後來又有其他繳費，不能一併刪除報名；請駁回後重新申請")
        conn.execute("UPDATE payments SET refunded_at = ? WHERE id = ?", (clock.ts(now), p["id"]))
        for r in future:
            conn.execute("UPDATE lessons SET status = 'cancelled', status_note = ? WHERE id = ?",
                         (f"退款：{x['reason']}", r["id"]))
            _notify_both(conn, r["id"], "課堂取消", now)
            cancelled.append(r["id"])
        conn.execute("UPDATE payment_extensions SET status = 'rejected', decided_by = ?, decided_at = ?, "
                     "decision_note = '這筆繳費已退款' WHERE payment_id = ? AND status = 'pending'",
                     (session.user_id, clock.ts(now), p["id"]))
        if x["close_enrollment"]:
            _close(conn, p["enrollment_id"])
    status = "approved" if approve else "rejected"
    conn.execute("UPDATE refund_requests SET status = ?, decided_by = ?, decided_at = ?, decision_note = ? "
                 "WHERE id = ?", (status, session.user_id, clock.ts(now), note, refund_id))
    summary = f"{'核准' if approve else '駁回'}退款：{what} NT${x['amount']:,}（原因：{x['reason']}）"
    if cancelled:
        summary += f"，取消 {len(cancelled)} 堂還沒上的課"
    if approve and x["close_enrollment"]:
        summary += "，一併刪除報名"
    audit.log(conn, session.user_id, f"refund.{status}", "payment", p["id"],
              after={"amount": x["amount"], "note": note, "cancelled_lessons": cancelled}, summary=summary, now=now)
