#!/usr/bin/env python3
"""開發端：檢查更新公告能不能公開（規則見 docs/更新公告規範.md）。不可交付給門市。

  python tools/check_notes.py            檢查目前版本
  python tools/check_notes.py 1.1.8      檢查指定版本

只認得字眼，看不懂意思：通過之後仍要人工再看一次，並請使用者審閱。
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scs import release_notes, updater  # noqa: E402

MAX_ITEMS = 6
MAX_CHARS = 45
# (不能出現的字眼, 為什麼／建議寫法)
BLOCKED = [
    (r"授權|金鑰|私鑰|公鑰|簽章|憑證|機器碼|撤銷|破解|反編譯", "授權機制 → 「提升系統穩定性」或不寫"),
    (r"加密|解密|雜湊|密碼|scrypt|sha-?\d*|ed25519|hmac|aes|token", "資料保護方式 → 「加強資料保護」"),
    (r"漏洞|繞過|攻擊|注入|竄改|防護|資安|後門|備援帳號|救援碼", "安全性細節 → 「提升系統安全性」"),
    (r"稽核|指紋|錨點|唯讀|時間倒退|倒填", "內部檢查機制 → 不寫，或只寫使用者看到的結果"),
    (r"資料庫|資料表|欄位|索引|快取|sql|schema|migration|交易鎖", "資料庫細節 → 「某某頁面開啟更快」或只寫新功能"),
    (r"https?:|www\.|github|伺服器|儲存庫|\bapi\b|網址", "網路位置 → 不寫"),
    (r"[A-Za-z]:\\|%\w+%|~/|\b\w+\.(?:py|db|exe|txt|json|dll|scsupd)\b|路徑|登錄檔", "檔案位置 → 不寫"),
    (r"\b\w+_\w+\b|\w+\(\)|python|pyside|\bqt\b|模組|函式|程式碼|重構", "程式內部名稱 → 不寫"),
    (r"單元測試|測試案例|\d+ ?個測試|\bci\b", "開發過程 → 不寫"),
    (r"09\d{2}-?\d{3}-?\d{3}|[\w.]+@[\w.]+", "個人資料 → 不寫"),
]


def check(items):
    """回傳問題清單；空的表示通過。"""
    out = []
    if not items:
        return ["還沒有寫這一版的公告（scs/release_notes.py 的 NOTES）"]
    if len(items) > MAX_ITEMS:
        out.append(f"有 {len(items)} 點，最多 {MAX_ITEMS} 點")
    for x in items:
        if len(x) > MAX_CHARS:
            out.append(f"「{x}」有 {len(x)} 個字，最多 {MAX_CHARS} 個字")
        for pattern, why in BLOCKED:
            m = re.search(pattern, x, re.IGNORECASE | re.ASCII)
            if m:
                out.append(f"「{x}」不能出現「{m.group(0)}」：{why}")
    return out


def approved_text(version):
    """通過檢查的公告文字；沒通過就結束程式（發布工具用）。"""
    problems = check(release_notes.NOTES.get(version))
    if problems:
        sys.exit(f"{version} 的更新公告不能發布：\n" + "\n".join(f"  ✗ {p}" for p in problems)
                 + "\n規則見 docs/更新公告規範.md")
    return release_notes.text(version)


def main():
    version = sys.argv[1] if len(sys.argv) > 1 else updater.version_of_code(ROOT)
    print(f"{version} 的更新公告通過自動檢查：\n{approved_text(version)}\n\n"
          "請再人工對照 docs/更新公告規範.md 看一次，並請使用者審閱後才發布。")


if __name__ == "__main__":
    main()
