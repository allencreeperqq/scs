#!/usr/bin/env python3
"""打包後檢查（只在建置時執行，不會放進安裝檔）：dist\\SCS 裡每個 .exe／.dll／.pyd 需要的 DLL，
都必須「在安裝檔裡」或「是乾淨的 Windows 10／11 本來就有的」。

GitHub 的建置電腦裝了 Visual C++ 可轉散發套件等開發工具，程式在那裡跑得起來，不代表在門市的電腦上也可以；
所以這裡把 Visual C++ 執行階段（msvcp140.dll、vcruntime140.dll…）視為「Windows 沒有附」，一定要打包進去。

  python tools/check_bundle.py dist\\SCS
需要 pefile（只裝在建置用的虛擬環境）。有缺少的 DLL 或必要的 Qt 外掛時，結束碼 1，建置會停止。
"""
import os
import sys
from pathlib import Path

# 乾淨的 Windows 不一定有（需另外安裝 Visual C++ 可轉散發套件）：必須打包在安裝檔裡
VC_RUNTIME = {
    "msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll", "msvcp140_atomic_wait.dll", "msvcp140_codecvt_ids.dll",
    "vcruntime140.dll", "vcruntime140_1.dll", "vcruntime140_threads.dll", "concrt140.dll", "vccorlib140.dll",
    "vcomp140.dll", "mfc140.dll", "mfc140u.dll", "vcamp140.dll", "ucrtbased.dll", "vcruntime140d.dll",
}
# 程式一定要有的 Qt 外掛（相對 dist\SCS\_internal 任一處）
REQUIRED_PLUGINS = {
    "qwindows.dll": "視窗顯示（platforms）",
    "qschannelbackend.dll": "HTTPS 連線（tls，使用 Windows 內建的 Schannel）",
}


def main(dist):
    import pefile
    if hasattr(sys.stdout, "reconfigure"):          # Windows 主控台預設不是 UTF-8
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    dist = Path(dist)
    files = [p for p in dist.rglob("*") if p.is_file()]
    bundled = {p.name.lower() for p in files}
    system32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    problems, delay_notes, checked = [], [], 0
    for p in files:
        if p.suffix.lower() not in (".exe", ".dll", ".pyd"):
            continue
        try:
            pe = pefile.PE(str(p), fast_load=True)
            pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"],
                                                   pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT"]])
        except pefile.PEFormatError:
            continue
        checked += 1
        for attr, delayed in (("DIRECTORY_ENTRY_IMPORT", False), ("DIRECTORY_ENTRY_DELAY_IMPORT", True)):
            for entry in getattr(pe, attr, []):
                name = entry.dll.decode("ascii", "replace").lower()
                if name in bundled or name.startswith(("api-ms-win-", "ext-ms-")):
                    continue
                if name in VC_RUNTIME or not (system32 / name).exists():
                    msg = f"{p.relative_to(dist)} 需要 {name}，但安裝檔裡沒有" + \
                          ("（Visual C++ 執行階段，乾淨的 Windows 沒有）" if name in VC_RUNTIME else "，Windows 也沒有")
                    (delay_notes if delayed else problems).append(msg)
        pe.close()
    for plugin, what in REQUIRED_PLUGINS.items():
        if plugin not in bundled:
            problems.append(f"缺少 Qt 外掛 {plugin}：{what}")
    vc = sorted(n for n in bundled if n in VC_RUNTIME)
    print(f"檢查了 {checked} 個執行檔／DLL；安裝檔內附的 Visual C++ 執行階段：{', '.join(vc) or '（無）'}")
    for n in delay_notes:
        print("（延遲載入，用到才需要）" + n)
    if problems:
        print("\n✘ 依賴不足：")
        for n in problems:
            print("  - " + n)
        return 1
    print("✔ 所有必要的 DLL 都在安裝檔裡，或是 Windows 本來就有")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else r"dist\SCS"))
