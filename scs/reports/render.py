"""把報表資料排成 HTML（再由 ui/pdf.py 轉成 PDF）。純文字處理，不依賴 Qt。"""
from html import escape

CSS = """
body { font-family: 'Microsoft JhengHei', 'Noto Sans CJK TC', sans-serif; font-size: 11pt; color: #222; }
h1 { font-size: 20pt; margin: 0 0 4px 0; }
h2 { font-size: 15pt; margin: 14px 0 4px 0; border-bottom: 1px solid #888; }
table { border-collapse: collapse; width: 100%; }
th { background: #e8eef5; font-weight: bold; }
th, td { border: 1px solid #999; padding: 2px 4px; }
.muted { color: #666; }
.bad { color: #b00020; font-weight: bold; }
.big { font-size: 11pt; }
"""


def _e(x):
    return escape("" if x is None else str(x))


def _table(headers, rows):
    out = ["<table width='100%' cellspacing='0' cellpadding='4' border='1'><tr>"]
    out += [f"<th>{_e(h)}</th>" for h in headers]
    out.append("</tr>")
    if not rows:
        out.append(f"<tr><td colspan='{len(headers)}' class='muted'>（無）</td></tr>")
    for r in rows:
        out.append("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>")
    out.append("</table>")
    return "".join(out)


def _check(c):
    return f"{_e(c[0])}<br/><span class='muted'>{_e(c[1])}</span>" if c else "<span class='bad'>未簽到</span>"


SECTIONS = [("summary", "本月摘要"), ("teachers", "老師堂數"), ("students", "學生堂數"), ("details", "上課明細"),
            ("leaves", "請假／調課紀錄"), ("extensions", "到期日延長紀錄"), ("rentals", "練團室租借")]
NUMS = "一二三四五六七八九十"


def _sec_summary(rep):
    t = rep["totals"]
    out = [f"<p class='big'>完成 <b>{t['completed']}</b> 堂　缺席（扣堂）<b>{t['absent']}</b> 堂　"
           f"請假 <b>{t['leave']}</b> 堂　取消 <b>{t['cancelled']}</b> 堂　尚未上課 <b>{t['scheduled']}</b> 堂</p>"]
    if rep["review_issues"]:
        out.append("<p class='bad'>每日核對異常：" + "；".join(
            f"{_e(i['date'])} {_e(i['state'])}{('（' + _e(i['reason']) + '）') if i['reason'] else ''}"
            for i in rep["review_issues"]) + "</p>")
    out.append(_table(["時間", "事件", "操作者"],
                      [[_e(e["ts"][5:16]), _e(e["summary"]), _e(e["by_name"] or "系統")]
                       for e in rep["summary_events"]]))
    return "".join(out)


def _sec_teachers(rep):
    return _table(["老師", "已完成", "學生缺席（不計）", "請假"],
                  [[_e(n), f"<b>{s['completed']}</b>", s["student_absent"], s["leave"]]
                   for n, s in sorted(rep["teacher_stats"].items())])


def _sec_students(rep):
    scope = "全部在學學生（含本月沒排課）" if rep.get("student_scope") == "all" else "本月有排課的學生"
    note = f"<p class='muted'>列出：{scope}；剩餘堂數計算至 {_e(rep['as_of'])}"
    if rep.get("on_leave_count"):
        note += f"；標記「休」的 {rep['on_leave_count']} 位學生不列出"
    return note + "</p>" + _table(
        ["學生", "本月完成", "本月缺席", "本月請假", "剩餘堂數", "已作廢", "最近到期日"],
        [[_e(s["student"]), s["completed"], s["absent"], s["leave"], f"<b>{s['remaining']}</b>",
          s["forfeited"], _e(s["next_expiry"])] for s in rep["student_stats"]])


def _sec_details(rep):
    return _table(["日期", "時段", "學生", "剩餘堂數", "老師", "課程", "教室", "學生簽到／登記人", "老師簽到／登記人", "狀態"],
                  [[_e(d["date"][5:]), _e(d["time"]), _e(d["student"]), f"<b>{d['remaining']}</b>",
                    _e(d["teacher"]), _e(d["course"]), _e(d["room"]),
                    _check(d["student_check"]) if d["status_code"] != "cancelled" else "",
                    _check(d["teacher_check"]) if d["status_code"] != "cancelled" else "",
                    _e(d["status"]) + (f"<br/><span class='muted'>{_e(d['note'])}</span>" if d["note"] else "")]
                   for d in rep["details"]])


def _sec_leaves(rep):
    return _table(["原上課時間", "學生", "老師", "請假方", "假別", "通知方式", "原因", "事先請假", "調課至", "登記人"],
                  [[_e(lr["lesson_date"][5:] + " " + lr["start_time"]), _e(lr["student"]), _e(lr["teacher"]),
                    "學生" if lr["party"] == "student" else "老師", _e(lr["leave_type"]), _e(lr["notify_method"]),
                    _e(lr["reason"]), "是" if lr["is_in_advance"] else "<span class='bad'>否</span>",
                    _e(lr["makeup"] or "未安排"), _e(lr["by_name"])] for lr in rep["leaves"]])


def _sec_extensions(rep):
    status = {"pending": "待核准", "approved": "已核准", "rejected": "已駁回"}
    return _table(["學生", "天數", "原因", "狀態", "申請人", "核准／駁回人"],
                  [[_e(x["student"]), x["days"], _e(x["reason"]), status[x["status"]],
                    _e(x["requested_name"]), _e(x["decided_name"] or "")] for x in rep["extensions"]])


def _sec_rentals(rep):
    rt = rep["rental_totals"]
    return (f"<p>有來練 <b>{rt['attended']}</b> 場（共 {rt['hours']} 小時）　沒來 <b>{rt['no_show']}</b> 場　"
            f"尚未確認 <b>{rt['unknown']}</b> 場　取消 <b>{rt['cancelled']}</b> 場</p>"
            + _table(["日期", "時段", "時數", "練團室", "租借者", "電話", "是否來練", "備註"],
                     [[_e(r["date"][5:]), _e(r["time"]), r["hours"], _e(r["room"]), _e(r["renter"]), _e(r["phone"]),
                       f"<span class='bad'>{_e(r['status'])}</span>" if r["status_code"] in ("no_show", "unknown")
                       else _e(r["status"]), _e(r["note"])] for r in rep["rentals"]]))


def monthly_html(rep, title_filter="", sections=None):
    """sections：要印的區塊代號集合（見 SECTIONS）；None = 全部。編號會依實際印出的區塊重新排。"""
    y, m = rep["year"], rep["month"]
    want = set(sections) if sections is not None else {k for k, _ in SECTIONS}
    if title_filter and not rep.get("rentals"):
        want.discard("rentals")          # 依老師／學生篩選時沒有租借資料
    parts = [f"<html><head><style>{CSS}</style></head><body>",
             f"<h1>{y} 年 {m} 月 上課月報表{_e(title_filter)}</h1>",
             f"<p class='muted'>產生時間 {_e(rep['generated_at'])}　產生者 {_e(rep['generated_by'])}　"
             f"稽核紀錄完整性：{'正常' if rep['audit_chain_ok'] else '<span class=bad>異常，請通知管理員</span>'}"
             + (f"　稽核指紋：第 {rep['audit_fingerprint'][0]} 筆 #{rep['audit_fingerprint'][1]}"
                if rep.get("audit_fingerprint") else "") + "</p>"]
    n = 0
    for key, title in SECTIONS:
        if key not in want:
            continue
        if key == "rentals" and rep.get("rentals") is None:
            continue
        parts.append(f"<h2>{NUMS[n]}、{title}</h2>")
        parts.append(globals()["_sec_" + key](rep))
        n += 1
    parts.append("</body></html>")
    return "".join(parts)


def week_html(w):
    wd = "一二三四五六日"
    head = ["時段"] + [f"{d[5:]}（{wd[i]}）" for i, d in enumerate(w["days"])]
    rows = []
    for s in w["slots"]:
        row = [f"<b>{_e(s)}</b>"]
        for d in w["days"]:
            c = w["grid"][d].get(s)
            row.append(f"{_e(c['student'])}（剩 <b>{c['remaining']}</b> 堂）<br/><span class='muted'>{_e(c['course'])}・"
                       f"{_e(c['room'])}<br/>{_e(c['status'])}</span>" if c else "")
        rows.append(row)
    return (f"<html><head><style>{CSS}</style></head><body>"
            f"<h1>{_e(w['teacher'])}　週行程表</h1>"
            f"<p class='muted'>{_e(w['days'][0])} ～ {_e(w['days'][-1])}　剩餘堂數計算至 {_e(w['as_of'])}</p>"
            f"{_table(head, rows)}</body></html>")
