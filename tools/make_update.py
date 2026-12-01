#!/usr/bin/env python3
"""開發端：產生並簽章「程式更新包」（不可交付給門市）。

  python tools/make_update.py --notes "修正某某問題"
  → dist/DreamON-Update-<版本>.scsupd

用 ~/.scs/developer_private.key 簽章（和授權同一把私鑰）；版本取自 scs/__init__.py。
min_runtime 取自 packaging/launcher.py 的 RUNTIME_VERSION：換了 Python／Qt／套件時要加 1，
舊安裝版就不會套用這個更新包，會提示下載完整安裝檔。
發布：gh release upload v<版本> dist/DreamON-Update-<版本>.scsupd
"""
import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scs import updater  # noqa: E402
from tools.license_tool import DEFAULT_HOME, load_key, public_b64  # noqa: E402


def runtime_version():
    text = (ROOT / "packaging" / "launcher.py").read_text(encoding="utf-8")
    return int(re.search(r"RUNTIME_VERSION\s*=\s*(\d+)", text).group(1))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--notes", default="", help="更新說明（門市匯入時會看到）")
    ap.add_argument("--key", default=str(DEFAULT_HOME / "developer_private.key"))
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    key = load_key(a.key)
    if public_b64(key) != updater.public_key_of_code(ROOT):
        sys.exit("私鑰和程式內建的公鑰不一致，門市不會接受這個更新包")
    version = updater.version_of_code(ROOT)
    out = Path(a.out) if a.out else ROOT / "dist" / f"DreamON-Update-{version}{updater.SUFFIX}"
    m = updater.build_package(ROOT, out, key, runtime_version(), a.notes)
    print(f"更新包：{out}（版本 {m['version']}，{len(m['files'])} 個檔案，{out.stat().st_size // 1024} KB，"
          f"需要執行環境 ≥ {m['min_runtime']}）")


if __name__ == "__main__":
    main()
