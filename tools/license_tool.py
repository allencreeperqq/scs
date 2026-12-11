#!/usr/bin/env python3
"""開發端專用授權工具 —— 不可交付給門市。

私鑰與「已簽發授權登記簿」都放在開發端電腦的 ~/.scs/（可用 --home 指定）：
  ~/.scs/developer_private.key   簽章私鑰（遺失就無法再簽發或撤銷，請備份）
  ~/.scs/registry.json           簽發過的授權與撤銷狀態

常用流程：
  1. 第一次：產生金鑰、設定撤銷清單網址（之後打包的程式會內建這兩個值）
       python tools/license_tool.py genkey
       python tools/license_tool.py set-url https://<你的帳號>.github.io/scs/revocation.txt
  2. 簽發授權（門市在「系統管理 → 授權」可看到本機機器碼）。預設不限期，只有你撤銷才會失效
       python tools/license_tool.py issue --customer 某某音樂教室 --machine <機器碼>
     （需要試用期等有期限的授權時，加上 --months 3 或 --expires 2027-06-30）
  3. 查看已簽發的授權
       python tools/license_tool.py list
  4. 停止某門市的授權（撤銷）→ 產生新的撤銷清單 → 上傳到上面的網址
       python tools/license_tool.py revoke <授權編號> --reason 合約終止
       python tools/license_tool.py publish-crl --out revocation.txt
     門市程式每天下載一次，下載到新清單後開啟時會顯示「開發者已經停止更新維護該系統，本軟體仍可正常使用」，
     按確定後仍可使用全部功能，但不能再更新程式（v0.8 起；之前的版本會變唯讀）。
  5. 恢復授權：unrevoke <授權編號>，再 publish-crl 上傳一次。
"""
import argparse
import base64
import json
import secrets
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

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


def issue_license(key, registry, customer, expires_on=None, machine="*", now=None):
    """expires_on=None 表示不限期，直到開發端撤銷。"""
    now = now or datetime.now()
    if expires_on is not None:
        date.fromisoformat(expires_on)
    payload = {"type": "license", "license_id": "L-" + secrets.token_hex(6), "customer": customer,
               "machine": machine, "issued_at": now.date().isoformat(), "expires_on": expires_on,
               "features": ["all"]}
    registry.licenses.append({**payload, "revoked": False, "revoked_at": None, "reason": None})
    registry.save()
    return sign(key, payload), payload


def issue_root_reset(key, machine, hours=72, now=None):
    """最高管理員密碼重設檔：綁定機器碼、hours 小時內有效、只能用一次。"""
    if not machine or machine == "*":
        raise SystemExit("重設檔一定要指定門市的機器碼")
    now = now or datetime.now()
    payload = {"type": "root_reset", "machine": machine, "nonce": secrets.token_hex(8),
               "issued_at": now.strftime("%Y-%m-%d %H:%M:%S"),
               "expires_at": (now + timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")}
    return sign(key, payload), payload


def set_revoked(registry, license_id, revoked, reason=None, now=None):
    lic = registry.find(license_id)
    lic["revoked"] = revoked
    lic["revoked_at"] = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S") if revoked else None
    lic["reason"] = reason if revoked else None
    registry.save()
    return lic


PAGES_DIR = DEFAULT_HOME / "pages"     # GitHub Pages 儲存庫（dreamon-license）的本機副本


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


# ---------- 雲端授權（v1.0.1）：發布到 GitHub Pages，門市自動取得，不必傳授權檔 ----------

def cloud_payload(entry):
    """公開清單用的授權：不含門市名稱、機器碼只放雜湊（scs.license.machine_hash）。"""
    from scs.license import machine_hash
    if entry.get("machine", "*") == "*":
        raise SystemExit("不綁機器碼的授權不能發布到 GitHub（公開清單裡任何人都拿得到）")
    return {"type": "license", "license_id": entry["license_id"], "customer": "",
            "machine": machine_hash(entry["machine"]), "issued_at": entry["issued_at"],
            "expires_on": entry["expires_on"], "features": entry.get("features", ["all"])}


def mark_cloud(key, registry, license_id):
    """把這份授權加進雲端清單（簽一份公開用的授權存進登記簿）。"""
    entry = registry.find(license_id)
    entry["cloud_blob"] = sign(key, cloud_payload(entry))
    registry.save()
    return entry


def build_bundle(key, registry, now=None):
    blobs = [l["cloud_blob"] for l in registry.licenses if l.get("cloud_blob")]
    payload = {"type": "license_bundle", "issued_at": (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S"),
               "licenses": blobs}
    return sign(key, payload), payload


def publish_cloud(key, registry, pages_dir=PAGES_DIR):
    """把雲端授權清單與維護狀態清單一起推送到 GitHub Pages。回傳 (成功與否, 訊息)。"""
    bundle, payload = build_bundle(key, registry)
    crl, _ = build_crl(key, registry)
    ok, msg = push_to_pages({"licenses.txt": bundle, "revocation.txt": crl}, "更新授權清單與維護狀態清單", pages_dir)
    return ok, f"{msg}（雲端授權 {len(payload['licenses'])} 份）"


def build_crl(key, registry, now=None):
    payload = {"type": "revocation_list",
               "issued_at": (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S"),
               "revoked": sorted(l["license_id"] for l in registry.licenses if l["revoked"])}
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
    expires = a.expires or ((date.today() + timedelta(days=round(a.months * 30.4))).isoformat() if a.months
                            else None)
    key, reg = load_key(key_path), Registry(reg_path)
    blob, payload = issue_license(key, reg, a.customer, expires, a.machine)
    Path(a.out).write_text(blob + "\n", encoding="utf-8")
    if getattr(a, "publish", False):
        mark_cloud(key, reg, payload["license_id"])
        ok, msg = publish_cloud(key, reg)
        print(("✔ 已發布到 GitHub，門市連網後幾分鐘內自動啟用：" if ok else "✘ 發布失敗：") + msg)
    print(f"已簽發 {payload['license_id']}：{payload['customer']}，到期日 {expires or '不限期（直到撤銷）'}，"
          f"機器 {payload['machine']}\n授權檔：{a.out}（交給門市，在「系統管理 → 授權」匯入）")


def cmd_list(a):
    _, reg_path = paths(a)
    reg = Registry(reg_path)
    if not reg.licenses:
        print("尚未簽發任何授權")
    today = date.today().isoformat()
    for l in reg.licenses:
        state = ("已撤銷" if l["revoked"] else "已過期" if l["expires_on"] and l["expires_on"] < today else "有效")
        print(f"{l['license_id']}  {state:<4}  {l['customer']}  到期 {l['expires_on'] or '不限期'}  機器 {l['machine']}"
              + (f"  撤銷原因：{l['reason']}" if l["revoked"] else ""))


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


def cmd_publish_license(a):
    key_path, reg_path = paths(a)
    key, reg = load_key(key_path), Registry(reg_path)
    if a.license_id:
        mark_cloud(key, reg, a.license_id)
    ok, msg = publish_cloud(key, reg)
    print(("✔ " if ok else "✘ ") + msg)


def cmd_reset_root(a):
    key_path, _ = paths(a)
    blob, p = issue_root_reset(load_key(key_path), a.machine, a.hours)
    Path(a.out).write_text(blob + "\n", encoding="utf-8")
    print(f"重設檔：{a.out}（機器 {p['machine']}，有效到 {p['expires_at']}，只能用一次）\n"
          "門市在登入畫面按「忘記最高管理員密碼？」匯入。")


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
    i = sub.add_parser("issue", help="簽發授權")
    i.add_argument("--customer", required=True)
    g = i.add_mutually_exclusive_group()
    g.add_argument("--expires", help="到期日 YYYY-MM-DD")
    g.add_argument("--months", type=int, help="有效月數（不填 = 不限期，直到撤銷）")
    i.add_argument("--machine", default="*", help="門市機器碼；* 表示不綁定")
    i.add_argument("--out", default="license.txt")
    i.set_defaults(f=cmd_issue)
    sub.add_parser("list", help="列出已簽發授權").set_defaults(f=cmd_list)
    r = sub.add_parser("revoke", help="撤銷授權")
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
    i.add_argument("--publish", action="store_true", help="同時發布到 GitHub（門市自動取得，不必傳檔案）")
    pl = sub.add_parser("publish-license", help="把已簽發的授權發布到 GitHub（門市自動取得）")
    pl.add_argument("license_id", nargs="?", help="不填 = 只重新推送目前的清單")
    pl.set_defaults(f=cmd_publish_license)
    rr = sub.add_parser("reset-root", help="產生最高管理員密碼重設檔")
    rr.add_argument("--machine", required=True, help="門市機器碼")
    rr.add_argument("--hours", type=int, default=72, help="有效時數（預設 72）")
    rr.add_argument("--out", default="root_reset.txt")
    rr.set_defaults(f=cmd_reset_root)
    sub.add_parser("machine", help="顯示本機機器碼").set_defaults(f=cmd_machine)
    a = p.parse_args()
    a.f(a)


if __name__ == "__main__":
    main()
