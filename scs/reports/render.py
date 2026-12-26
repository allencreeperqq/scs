"""把報表資料排成 HTML（再由 ui/pdf.py 轉成 PDF）。純文字處理，不依賴 Qt。"""
from html import escape

CSS = """
body { font-family: 'Microsoft JhengHei', 'Noto Sans CJK TC', sans-serif; font-size: 11pt; color: #222; }
h1 { font-size: 20pt; margin: 0 0 4px 0; }
.store { font-size: 13pt; font-weight: bold; color: #22303f; margin: 0 0 2px 0; }
h2 { font-size: 15pt; margin: 14px 0 4px 0; border-bottom: 1px solid #888; }
table { border-collapse: collapse; width: 100%; }
th { background: #e8eef5; font-weight: bold; }
th, td { border: 1px solid #999; padding: 2px 4px; }
.muted { color: #666; }
.bad { color: #b00020; font-weight: bold; }
.big { font-size: 11pt; }
h3 { font-size: 12pt; margin: 10px 0 2px 0; }
.warn { background: #fff1e6; }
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
    return [(c[0], ""), (c[1], "muted")] if c else [("未簽到", "bad")]


class Grid:
    """純文字的大表格：每格是 [(一行文字, 樣式)]，樣式為 ""、"b"（粗體）、"muted"（灰）、"bad"（紅字粗體）。

    上課明細一個月可能有上千列，用 HTML 排版要好幾秒；PDF 直接照這個資料畫（ui/pdf.py），to_html() 只給預覽與測試用。
    """
    TAGS = {"": "{}", "b": "<b>{}</b>", "muted": "<span class='muted'>{}</span>", "bad": "<span class='bad'>{}</span>"}

    def __init__(self, title, headers, rows):
        self.title, self.headers, self.rows = title, headers, rows

    def to_html(self):
        return f"<h2>{_e(self.title)}</h2>" + _table(self.headers, [
            ["<br/>".join(self.TAGS[style].format(_e(text)) for text, style in cell) for cell in row]
            for row in self.rows])


SECTIONS = [("summary", "本月摘要"), ("overview", "全店總覽與查帳"), ("teachers", "老師堂數"), ("students", "學生堂數"), ("details", "上課明細"),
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


def _money(x):
    return f"NT${x:,.0f}"


def _sec_overview(rep):
    o = rep["overview"]
    L = o["lessons"]
    out = [f"<p class='big'>本月實收 <b>{_money(o['received']['amount'])}</b>（{o['received']['count']} 筆繳費）　"
           f"本月上課 <b>{L['completed']}</b> 堂（另缺席扣堂 {L['absent']} 堂）　"
           f"上課消耗金額 <b>{_money(o['consumed_value'])}</b></p>"]
    out.append(_table(["項目", "堂數／筆數", "金額", "說明"], [
        ["本月收款", f"{o['received']['count']} 筆", f"<b>{_money(o['received']['amount'])}</b>",
         "繳費日在本月、未沖銷的繳費"],
        ["本月退款", f"{o['refunded']['count']} 筆", _money(o["refunded"]["amount"]),
         f"本月核准的退款；收款減退款 <b>{_money(o['received']['amount'] - o['refunded']['amount'])}</b>"],
        ["本月沖銷", f"{o['voided']['count']} 筆", _money(o["voided"]["amount"]), "輸入錯誤而沖銷的繳費（不計入收款）"],
        ["已完成的課", f"{L['completed']} 堂", _money(sum(v['value'] for v in o['by_teacher'].values())),
         "金額＝每堂依該筆繳費的單堂價（金額 ÷ 堂數）"],
        ["缺席扣堂", f"{L['absent']} 堂",
         _money(o["consumed_value"] - sum(v['value'] for v in o['by_teacher'].values())), "學生未請假缺席，照樣扣堂"],
        ["請假／取消", f"{L['leave']} ／ {L['cancelled']} 堂", "—", "不扣堂"],
        ["尚未上課（已排）", f"{L['scheduled']} 堂", "—", "本月還沒發生的課"],
        ["到期作廢", f"{o['forfeited']['lessons']} 堂", _money(o["forfeited"]["value"]), "本月過了到期日、沒上完的堂數"],
        [f"預收款餘額（截至 {_e(o['as_of'])}）", f"{o['prepaid']['lessons']} 堂", f"<b>{_money(o['prepaid']['value'])}</b>",
         f"已收款、尚未上課也還沒到期的部分（{o['prepaid']['payments']} 筆繳費）"],
    ]))
    out.append("<h3>依課程</h3>")
    out.append(_table(["課程", "完成", "缺席扣堂", "消耗金額"],
                      [[_e(k), v["completed"], v["absent"], _money(v["value"])] for k, v in o["by_course"].items()]
                      + [["<b>合計</b>", f"<b>{L['completed']}</b>", f"<b>{L['absent']}</b>",
                          f"<b>{_money(o['consumed_value'])}</b>"]]))
    out.append("<h3>依老師（已完成的課）</h3>")
    out.append(_table(["老師", "完成堂數", "對應課程金額"],
                      [[_e(k), v["completed"], _money(v["value"])] for k, v in o["by_teacher"].items()]))
    out.append("<h3>本月收款（依期數）</h3>")
    trial = o.get("trials") or {"count": 0}
    out.append(_table(["期數", "筆數", "金額", "平均每期"],
                      [[f"{n} 期", v["count"], _money(v["amount"]), _money(v["amount"] / v["count"] / n)]
                       for n, v in o["by_periods"].items()]
                      + ([["體驗課（1 堂）", trial["count"], _money(trial["amount"]), "—"]] if trial["count"] else [])))
    mig = o.get("migrations") or []
    if mig:
        out.append(f"<h3>⚠ 資料移植：{len(mig)} 筆（手動輸入的舊系統剩餘堂數，不算本月收入）</h3>")
        out.append(_table(["輸入時間", "學生", "課程", "剩餘堂數", "到期日", "金額", "原繳費日", "說明", "輸入人"],
                          [[_e(m["created_at"][5:]), _e(m["student"]), _e(m["course"]), m["lessons"],
                            _e(m["valid_until"]), _money(m["amount"]) + ("<br/>（已沖銷）" if m["voided"] else ""),
                            _e(m["paid_on"]), _e(m["note"]), _e(m["by"])] for m in mig]))
    if o["refunds"]:
        from ..services.enrollments import STATUS_LABELS as RS
        out.append(f"<h3>退款申請：{len(o['refunds'])} 筆</h3>")
        out.append(_table(["申請時間", "學生", "課程", "繳費日", "原繳金額", "退款金額", "原因", "狀態", "申請人", "核准／駁回人"],
                          [[_e(r["requested_at"][5:]), _e(r["student"]), _e(r["course"]), _e(r["paid_on"]),
                            _money(r["paid"]), f"<b>{_money(r['amount'])}</b>", _e(r["reason"]), RS[r["status"]],
                            _e(r["requested_by"]), _e(r["decided_by"])] for r in o["refunds"]]))
    def anomaly_table(rows):
        return _table(["繳費日", "登記時間", "學生", "課程", "期數", "金額", "登記人", "原因"],
                      [[_e(a["paid_on"][5:]), _e(a["created_at"][5:]), _e(a["student"]), _e(a["course"]),
                        a["periods"], f"<b>{_money(a['amount'])}</b>" + ("<br/>（已沖銷）" if a["voided"] else ""),
                        _e(a["by"]), "<span class='bad'>" + "<br/>".join(_e(r) for r in a["reasons"]) + "</span>"]
                       for a in rows])

    odd = [a for a in o["anomalies"] if a["money"]]
    other = [a for a in o["anomalies"] if not a["money"]]
    out.append(f"<h3>⚠ 金額怪異的繳費：{len(odd)} 筆（請查帳）</h3>")
    out.append("<p class='muted'>檢查：金額為 0；每期金額和同類繳費的中位數差超過 25%；尾數不是整十；"
               "3 天內同一課程重複繳費。被標示不一定是錯，請核對收據。</p>")
    out.append(anomaly_table(odd))
    out.append(f"<h3>登記方式需留意的繳費：{len(other)} 筆</h3>")
    out.append("<p class='muted'>金額看起來正常，但屬於：補登過去日期、非營業時間登記，或本月沖銷。</p>")
    out.append(anomaly_table(other))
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


def _details_grid(rep, title):
    def one(x, style=""):
        return [("" if x is None else str(x), style)]
    rows = []
    for d in rep["details"]:
        cancelled = d["status_code"] == "cancelled"
        rows.append([one(d["date"][5:]), one(d["time"]), one(d["student"]), one(d["remaining"], "b"), one(d["teacher"]),
                     one(d["course"]), one(d["room"]),
                     one("") if cancelled else _check(d["student_check"]),
                     one("") if cancelled else _check(d["teacher_check"]),
                     one(d["status"]) + (one(d["note"], "muted") if d["note"] else [])])
    return Grid(title, ["日期", "時段", "學生", "剩餘堂數", "老師", "課程", "教室", "學生簽到／登記人", "老師簽到／登記人",
                        "狀態"], rows)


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


def _store_line(rep):
    return f"<p class='store'>{_e(rep['store'])}</p>" if rep.get("store") else ""


def monthly_parts(rep, title_filter="", sections=None):
    """月報內容，依序是 HTML 文字或 Grid（上課明細）。

    sections：要印的區塊代號集合（見 SECTIONS）；None = 全部。編號會依實際印出的區塊重新排。
    """
    y, m = rep["year"], rep["month"]
    want = set(sections) if sections is not None else {k for k, _ in SECTIONS}
    if title_filter and not rep.get("rentals"):
        want.discard("rentals")          # 依老師／學生篩選時沒有租借資料
    parts = [_store_line(rep)
             + f"<h1>{y} 年 {m} 月 上課月報表{_e(title_filter)}</h1>"
             + f"<p class='muted'>產生時間 {_e(rep['generated_at'])}　產生者 {_e(rep['generated_by'])}　"
             f"稽核紀錄完整性：{'正常' if rep['audit_chain_ok'] else '<span class=bad>異常，請通知管理員</span>'}"
             + (f"　稽核指紋：第 {rep['audit_fingerprint'][0]} 筆 #{rep['audit_fingerprint'][1]}"
                if rep.get("audit_fingerprint") else "") + "</p>"]
    n = 0
    for key, title in SECTIONS:
        if key not in want:
            continue
        if key == "rentals" and rep.get("rentals") is None:
            continue
        if key == "overview" and not rep.get("overview"):
            continue                     # 依老師／學生篩選時不印全店資料
        title = f"{NUMS[n]}、{title}"
        n += 1
        if key == "details" and rep["details"]:
            parts.append(_details_grid(rep, title))
            continue
        body = _table(["日期", "時段", "學生"], []) if key == "details" else globals()["_sec_" + key](rep)
        text = f"<h2>{title}</h2>" + body
        if isinstance(parts[-1], str):
            parts[-1] += text
        else:
            parts.append(text)
    return [page(p) if isinstance(p, str) else p for p in parts]


def page(body):
    return f"<html><head><style>{CSS}</style></head><body>{body}</body></html>"


def monthly_html(rep, title_filter="", sections=None):
    """整份月報的 HTML（內容和 PDF 相同；預覽與測試用）。"""
    return "".join(p if isinstance(p, str) else p.to_html() for p in monthly_parts(rep, title_filter, sections))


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
    return (f"<html><head><style>{CSS}</style></head><body>{_store_line(w)}"
            f"<h1>{_e(w['teacher'])}　週行程表</h1>"
            f"<p class='muted'>{_e(w['days'][0])} ～ {_e(w['days'][-1])}　剩餘堂數計算至 {_e(w['as_of'])}</p>"
            f"{_table(head, rows)}</body></html>")
