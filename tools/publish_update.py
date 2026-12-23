#!/usr/bin/env python3
"""開發端：發布線上更新（門市在「設定 → 程式更新」就能下載安裝）。不可交付給門市。

  python tools/publish_update.py            # 只產生檔案到 dist/
  python tools/publish_update.py --publish  # 產生後發布到更新儲存庫的 Releases

更新說明一律用 scs/release_notes.py 這一版的文字（門市看到的都是同一份），沒通過 tools/check_notes.py 就不會發布。
流程與哪些事情不能公開，見 docs/更新公告規範.md。

會產生：
  dist/SSMC-Update-<版本>.scsupd   程式更新包（開發端簽章）
  dist/update.txt                     更新資訊（開發端簽章；門市程式讀 Releases「最新版」的這個檔案）
--publish 時另外把完整安裝檔 SSMC-Setup-<版本>.exe 一起放上去：本機 dist/ 沒有的話，
會從原始碼儲存庫（私人）該版本的 Release 下載（CI 建好的那份）。

更新儲存庫（scs/update_feed.py 的 UPDATE_REPO）是公開的、只放發布檔案，和授權用的 dreamon-license 分開。
"""
import argparse
import hashlib
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scs import update_feed, updater  # noqa: E402
from tools.check_notes import approved_text  # noqa: E402
from tools.license_tool import DEFAULT_HOME, load_key, public_b64, sign  # noqa: E402
from tools.make_update import runtime_version  # noqa: E402

SOURCE_REPO = "allencreeperqq/scs"


def build(key, notes, installer=None, out_dir=ROOT / "dist"):
    """產生更新包與簽章的 update.txt，回傳 (更新包路徑, update.txt 路徑, payload)。"""
    version = updater.version_of_code(ROOT)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    pkg = out_dir / f"SSMC-Update-{version}{updater.SUFFIX}"
    updater.build_package(ROOT, pkg, key, runtime_version(), notes)
    inst_sha = hashlib.sha256(Path(installer).read_bytes()).hexdigest() if installer else None
    payload = update_feed.make_feed(version, notes, runtime_version(), pkg,
                                    Path(installer).name if installer else None, inst_sha)
    feed = out_dir / update_feed.FEED_NAME
    feed.write_text(sign(key, payload) + "\n", encoding="utf-8")
    if update_feed.verify_feed(feed.read_text(encoding="utf-8"), public_b64(key)) is None:
        sys.exit("產生的更新資訊驗證失敗")
    return pkg, feed, payload


def fetch_installer(version, out_dir):
    path = Path(out_dir) / f"SSMC-Setup-{version}.exe"
    if not path.exists():
        print(f"從 {SOURCE_REPO} 的 v{version} 下載完整安裝檔…")
        subprocess.run(["gh", "release", "download", f"v{version}", "--repo", SOURCE_REPO,
                        "--pattern", path.name, "--dir", str(out_dir), "--clobber"], check=True)
    return path


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--key", default=str(DEFAULT_HOME / "developer_private.key"))
    ap.add_argument("--publish", action="store_true", help="發布到更新儲存庫的 Releases（gh release create）")
    ap.add_argument("--no-installer", action="store_true", help="不附完整安裝檔")
    a = ap.parse_args()
    key = load_key(a.key)
    if public_b64(key) != updater.public_key_of_code(ROOT):
        sys.exit("私鑰和程式內建的公鑰不一致，門市不會接受這個更新")
    version = updater.version_of_code(ROOT)
    notes = approved_text(version)
    out_dir = ROOT / "dist"
    installer = None if a.no_installer or not a.publish else fetch_installer(version, out_dir)
    pkg, feed, payload = build(key, notes, installer, out_dir)
    print(f"更新包：{pkg}（{payload['package']['size'] // 1024} KB）\n更新資訊：{feed}")
    if not a.publish:
        return
    files = [str(pkg), str(feed)] + ([str(installer)] if installer else [])
    body = (f"{notes}\n\n**已安裝 Student system of Music center（SSMC）或舊名 DreamON Class system**：在「設定 → 程式更新」按「下載並安裝更新」即可。\n"
            f"**第一次安裝**：下載 `SSMC-Setup-{version}.exe` 執行安裝（不需要系統管理員權限）。")
    subprocess.run(["gh", "release", "create", f"v{version}", "--repo", update_feed.UPDATE_REPO,
                    "--title", f"Student system of Music center (SSMC) {version}", "--notes", body, "--latest"] + files, check=True)
    print(f"已發布：https://github.com/{update_feed.UPDATE_REPO}/releases/tag/v{version}")


if __name__ == "__main__":
    main()
