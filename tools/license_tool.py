#!/usr/bin/env python3
"""開發端專用授權工具 —— 不可交付給門市。

私鑰與「已簽發授權登記簿」都放在開發端電腦的 ~/.scs/（可用 --home 指定）：
  ~/.scs/developer_private.key   簽章私鑰（遺失就無法再產生金鑰或發布維護狀態，請備份）
  ~/.scs/registry.json           產生過的授權與停止維護狀態

v1.1.1 起授權金鑰綁「門市名稱」：你輸入門市名稱產生一串金鑰，門市輸入同樣的名稱＋金鑰即可，
永久有效、不綁電腦（換電腦、重灌都用同一組）。門市名稱會顯示在門市程式的視窗標題與報表上。
只發給有付費的門市；金鑰外流的話，別家店的報表也會印著這家的名稱。
常用流程：
  1. 第一次：產生金鑰、設定維護狀態清單網址（之後打包的程式會內建這兩個值）
       python tools/license_tool.py genkey
       python tools/license_tool.py set-url https://<你的帳號>.github.io/dreamon-license/revocation.txt
  2. 產生授權金鑰（門市名稱要和門市輸入的一樣；空白、全形半形、英文大小寫不影響）
       python tools/license_tool.py issue --customer 某某音樂教室
  3. 查看產生過的授權
       python tools/license_tool.py list
  4. 停止更新維護 → 發布維護狀態清單（門市每天下載一次，設定頁的程式更新會顯示「已經停止更新」）
       某一家：python tools/license_tool.py revoke <授權編號> --reason 合約終止
       全部：  python tools/license_tool.py end-all
       發布：  python tools/license_tool.py publish-crl --push
     恢復：unrevoke <授權編號> 或 resume-all，再 publish-crl --push。
  5. 門市忘記帳號密碼：產生開發者備援金鑰（綁機器碼、預設 24 小時內有效、只能用一次）
       python tools/license_tool.py support --machine <機器碼>
     門市在登入畫面帳號輸入 ssmc，按登入後貼上金鑰，就能修改任何帳號的登入帳號與密碼。
"""
import argparse
import base64
import json
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

from scs import keycode  # noqa: E402

KEY_MODULE = Path(__file__).resolve().parent.parent / "scs" / "license_key.py"
DEFAULT_HOME = Path.home() / ".scs"


# ---------- 基本工具 ----------

def b64u(b):
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def sign(private_key, payload):
    body = b64u(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode())
    return body + "." + b64u(private_key.sign(body.encode()))


def public_b64(private_key):
    raw = private_key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(raw).decode()


def load_key(path):
    return serialization.load_pem_private_key(Path(path).expanduser().read_bytes(), password=None)


def read_key_module():
    ns = {}
    if KEY_MODULE.exists():
        exec(KEY_MODULE.read_text(encoding="utf-8"), ns)
    return ns.get("PUBLIC_KEY_B64", ""), ns.get("REVOCATION_URL", "")


def write_key_module(public_key_b64, url, path=KEY_MODULE):
    path.write_text(
        '"""開發端公鑰（Ed25519，base64）與撤銷清單網址。由 tools/license_tool.py 寫入，門市端不可修改。\n\n'
        'PUBLIC_KEY_B64 空字串：尚未設定 → 系統視為「無有效授權」並進入唯讀模式。\n'
        'REVOCATION_URL 空字串：不做線上撤銷檢查（只靠授權到期）。\n"""\n'
        f'PUBLIC_KEY_B64 = "{public_key_b64}"\n'
        f'REVOCATION_URL = "{url}"\n', encoding="utf-8")


# ---------- 登記簿 ----------

class Registry:
    def __init__(self, path):
        self.path = Path(path).expanduser()
        self.data = (json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists()
                     else {"licenses": []})

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")

    @property
    def licenses(self):
        return self.data["licenses"]

    def find(self, license_id):
        for lic in self.licenses:
            if lic["license_id"] == license_id:
                return lic
        raise SystemExit(f"找不到授權編號 {license_id}（用 list 查看）")


MACHINE_CHARS = set("0123456789abcdef")


def check_machine(machine):
    machine = (machine or "").strip().lower()
    if len(machine) != 16 or set(machine) - MACHINE_CHARS:
        raise SystemExit("機器碼應為 16 碼（0-9、a-f），請從門市「系統管理 → 授權」或登入畫面複製")
    return machine


def issue_key(key, registry, customer, machine=None, now=None):
    """產生授權金鑰（永久授權）。回傳 (金鑰文字, 登記簿紀錄)。

    預設綁門市名稱（customer，v1.1.1）；給 machine 則產生 v1.1.0 綁機器碼的金鑰（只留給測試用）。"""
    customer = keycode.store_display(customer)
    if not customer:
        raise SystemExit("請輸入門市名稱")
    now = now or datetime.now()
    serial = 1 + max((l.get("serial", 0) for l in registry.licenses), default=0)
    data = keycode.license_data(serial)
    if machine:
        machine = check_machine(machine)
        text = keycode.make(key, keycode.LICENSE, machine, data)
    else:
        text = keycode.make(key, keycode.STORE, keycode.store_binding(customer), data)
    entry = {"license_id": keycode.license_id(data), "serial": serial, "kind": "key" if machine else "store",
             "customer": customer, "machine": machine, "issued_at": now.date().isoformat(), "expires_on": None, "key": text,
             "revoked": False, "revoked_at": None, "reason": None}
    registry.licenses.append(entry)
    registry.save()
    return text, entry


def issue_support(key, machine, hours=24, now=None):
    """開發者備援金鑰：綁機器碼、hours 小時內有效、只能用一次。回傳 (金鑰文字, 到期時間)。"""
    from scs.support import new_key
    return new_key(key, check_machine(machine), hours, now)


def set_all_ended(registry, ended, now=None):
    registry.data["all_ended"] = bool(ended)
    registry.data["all_ended_at"] = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S") if ended else None
    registry.save()


def set_revoked(registry, license_id, revoked, reason=None, now=None):
    lic = registry.find(license_id)
    lic["revoked"] = revoked
    lic["revoked_at"] = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S") if revoked else None
    lic["reason"] = reason if revoked else None
    registry.save()
    return lic


PAGES_DIR = DEFAULT_HOME / "pages"     # GitHub Pages 儲存庫（維護狀態清單，repo 名稱 dreamon-license）的本機副本


def push_to_pages(files, message, pages_dir=PAGES_DIR):
    """把 {檔名: 內容} 寫進 GitHub Pages 儲存庫並推送；回傳 (成功與否, 訊息)。"""
    import subprocess
    pages = Path(pages_dir).expanduser()
    if not (pages / ".git").exists():
        return False, f"找不到 GitHub Pages 儲存庫：{pages}"

    def git(*args):
        return subprocess.run(["git", "-C", str(pages), *args], capture_output=True, text=True)
    git("pull", "-q", "--rebase", "origin", "main")
    for name, text in files.items():
        (pages / name).write_text(text + "\n", encoding="utf-8")
        git("add", name)
    if git("diff", "--cached", "--quiet").returncode == 0:
        return True, "內容沒有變動"
    r = git("commit", "-m", message)
    if r.returncode != 0:
        return False, r.stderr.strip() or r.stdout.strip()
    r = git("push", "-q", "origin", "main")
    if r.returncode != 0:
        return False, r.stderr.strip()
    return True, "已推送到 GitHub Pages（約 1～10 分鐘後生效）"


def push_crl_to_pages(blob, pages_dir=PAGES_DIR):
    """把撤銷清單（維護狀態清單）寫進 GitHub Pages 儲存庫並推送。"""
    return push_to_pages({"revocation.txt": blob}, "更新維護狀態清單", pages_dir)


def build_crl(key, registry, now=None):
    payload = {"type": "revocation_list",
               "issued_at": (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S"),
               "revoked": sorted(l["license_id"] for l in registry.licenses if l["revoked"]),
               "all_ended": bool(registry.data.get("all_ended"))}
    return sign(key, payload), payload


# ---------- 指令 ----------

def paths(a):
    home = Path(a.home).expanduser()
    return home / "developer_private.key", home / "registry.json"


def cmd_genkey(a):
    key_path, _ = paths(a)
    if key_path.exists():
        sys.exit(f"{key_path} 已存在，為避免覆蓋私鑰而停止")
    key_path.parent.mkdir(parents=True, exist_ok=True)
    key = Ed25519PrivateKey.generate()
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    key_path.chmod(0o600)
    write_key_module(public_b64(key), read_key_module()[1])
    print(f"私鑰：{key_path}（請備份到安全的地方）\n公鑰已寫入：{KEY_MODULE}")


def cmd_set_url(a):
    if a.url and not a.url.startswith("https://"):
        sys.exit("網址必須是 https://")
    pub, _ = read_key_module()
    write_key_module(pub, a.url)
    print(f"撤銷清單網址已寫入 {KEY_MODULE}：{a.url or '（停用線上撤銷）'}\n之後打包的程式才會使用新網址。")


def cmd_issue(a):
    key_path, reg_path = paths(a)
    text, entry = issue_key(load_key(key_path), Registry(reg_path), a.customer, a.machine)
    print(f"已產生 {entry['license_id']}：門市名稱「{entry['customer']}」（永久授權、不綁電腦）\n\n授權金鑰：\n{text}\n\n"
          f"把門市名稱「{entry['customer']}」和整串金鑰一起傳給門市：第一次設定時輸入，"
          "或由最高管理員在「系統管理 → 授權」輸入後按「啟用授權」。")


def cmd_list(a):
    _, reg_path = paths(a)
    reg = Registry(reg_path)
    if not reg.licenses:
        print("尚未簽發任何授權")
    today = date.today().isoformat()
    if reg.data.get("all_ended"):
        print(f"★ 已發布「全部停止更新維護」（{reg.data.get('all_ended_at')}）")
    for l in reg.licenses:
        state = ("停止維護" if l["revoked"] or reg.data.get("all_ended") else
                 "維護到期" if l.get("expires_on") and l["expires_on"] < today else "有效")
        print(f"{l['license_id']}  {state:<4}  {l['customer']}  { {'store': '門市金鑰', 'key': '機器金鑰'}.get(l.get('kind'), '舊版授權檔')}"
              f"" + (f"  機器 {l['machine']}" if l.get('machine') else "") + (f"  停止原因：{l['reason']}" if l["revoked"] else ""))


def cmd_revoke(a, revoked=True):
    _, reg_path = paths(a)
    lic = set_revoked(Registry(reg_path), a.license_id, revoked, getattr(a, "reason", None))
    print(f"{lic['license_id']}（{lic['customer']}）已{'撤銷' if revoked else '恢復'}。\n"
          "請執行 publish-crl 產生新的撤銷清單並上傳，門市下次下載後生效。")


def cmd_publish_crl(a):
    key_path, reg_path = paths(a)
    blob, payload = build_crl(load_key(key_path), Registry(reg_path))
    Path(a.out).write_text(blob + "\n", encoding="utf-8")
    _, url = read_key_module()
    print(f"撤銷清單：{a.out}（撤銷 {len(payload['revoked'])} 筆，時間 {payload['issued_at']}）")
    if getattr(a, "push", False):
        ok, msg = push_crl_to_pages(blob)
        print(("✔ " if ok else "✘ ") + msg)
    else:
        print(f"請上傳到：{url or '（尚未設定網址，請先執行 set-url）'}（或加上 --push 直接發布）")


def cmd_all(a, ended=True):
    _, reg_path = paths(a)
    set_all_ended(Registry(reg_path), ended)
    print(("已標示「全部停止更新維護」" if ended else "已取消「全部停止更新維護」")
          + "。請執行 publish-crl --push 發布，門市下次下載（約一天內）後生效。")


def cmd_support(a):
    key_path, _ = paths(a)
    text, expires = issue_support(load_key(key_path), a.machine, a.hours)
    print(f"開發者備援金鑰（機器 {a.machine.strip().lower()}，{expires:%Y-%m-%d %H:%M} 前有效，只能用一次）：\n{text}\n\n"
          "門市在登入畫面的帳號輸入 ssmc、按登入，再貼上這串金鑰。")


def cmd_machine(_):
    from scs.license import machine_id
    print(machine_id())


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--home", default=str(DEFAULT_HOME), help="私鑰與登記簿所在資料夾（預設 ~/.scs）")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("genkey", help="產生金鑰").set_defaults(f=cmd_genkey)
    u = sub.add_parser("set-url", help="設定撤銷清單網址（https）")
    u.add_argument("url")
    u.set_defaults(f=cmd_set_url)
    i = sub.add_parser("issue", help="產生授權金鑰（永久授權）")
    i.add_argument("--customer", required=True)
    i.add_argument("--machine", help=argparse.SUPPRESS)        # v1.1.0 綁機器碼的金鑰（已不使用）
    i.set_defaults(f=cmd_issue)
    sub.add_parser("list", help="列出產生過的授權").set_defaults(f=cmd_list)
    sub.add_parser("end-all", help="全部停止更新維護").set_defaults(f=cmd_all)
    sub.add_parser("resume-all", help="取消全部停止更新維護").set_defaults(f=lambda a: cmd_all(a, False))
    r = sub.add_parser("revoke", help="停止某一家的更新維護")
    r.add_argument("license_id")
    r.add_argument("--reason", default="")
    r.set_defaults(f=cmd_revoke)
    ur = sub.add_parser("unrevoke", help="恢復授權")
    ur.add_argument("license_id")
    ur.set_defaults(f=lambda a: cmd_revoke(a, False))
    c = sub.add_parser("publish-crl", help="產生撤銷清單（--push 直接發布到 GitHub Pages）")
    c.add_argument("--out", default="revocation.txt")
    c.add_argument("--push", action="store_true", help="同時寫入 ~/.scs/pages 並推送到 GitHub Pages")
    c.set_defaults(f=cmd_publish_crl)
    sp = sub.add_parser("support", help="產生開發者備援金鑰（門市忘記帳號密碼時用）")
    sp.add_argument("--machine", required=True, help="門市機器碼（登入畫面輸入 ssmc 後會顯示）")
    sp.add_argument("--hours", type=int, default=24, help="有效時數（預設 24）")
    sp.set_defaults(f=cmd_support)
    sub.add_parser("machine", help="顯示本機機器碼").set_defaults(f=cmd_machine)
    a = p.parse_args()
    a.f(a)


if __name__ == "__main__":
    main()
