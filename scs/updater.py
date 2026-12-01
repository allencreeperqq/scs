"""程式更新包：不必重新安裝，從「系統管理 → 授權」匯入更新包即可更新程式。

安裝檔分兩層：
  ・執行環境（SCS.exe：Python、Qt 等套件，版本號 RUNTIME）——只有重新安裝才會換
  ・程式碼（scs/、ui/、app.py）——可以用更新包替換

更新包（.scsupd）是 zip：
  manifest.json  {"type": "scs_update", "version", "min_runtime", "created_at", "notes", "files": {路徑: sha256}}
  manifest.sig   對 manifest.json 原始位元組的 Ed25519 簽章（base64），用開發端私鑰簽
  其他           程式檔案

匯入時檢查：開發端簽章、檔案雜湊、版本要比目前新、執行環境版本夠新。
解開到 <資料夾>/code/<版本>/；每次啟動時再驗證一次雜湊，沒問題才使用，否則自動退回安裝時的版本。

這個檔案只用標準函式庫和 cryptography，不 import 其他 scs 模組：啟動器（packaging/launcher.py）會在
載入程式之前，直接用檔案路徑載入它來挑選要執行的版本。
"""
import base64
import hashlib
import json
import re
import shutil
import sys
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath

PACKAGE_TYPE = "scs_update"
SUFFIX = ".scsupd"
CODE_DIRNAME = "code"
INCLUDE_TOP = ("scs", "ui")          # 這兩個資料夾 + app.py 會進更新包
INCLUDE_FILES = ("app.py",)
SKIP_PARTS = {"__pycache__"}
SKIP_SUFFIXES = {".pyc", ".pyo"}
MAX_FILES = 2000
MAX_TOTAL_BYTES = 50 * 1024 * 1024


class UpdateError(Exception):
    pass


# ---------- 版本 ----------

def parse_version(v):
    if not re.fullmatch(r"\d+(\.\d+){1,3}", str(v or "")):
        raise UpdateError(f"版本號格式不正確：{v}")
    return tuple(int(x) for x in str(v).split("."))


def version_of_code(code_dir):
    """從程式碼資料夾讀 scs/__init__.py 的 __version__。"""
    text = (Path(code_dir) / "scs" / "__init__.py").read_text(encoding="utf-8")
    m = re.search(r'__version__\s*=\s*"([^"]+)"', text)
    if not m:
        raise UpdateError("找不到程式版本號")
    return m.group(1)


def public_key_of_code(code_dir):
    """從程式碼資料夾的 scs/license_key.py 讀出開發端公鑰（不執行該檔案）。"""
    text = (Path(code_dir) / "scs" / "license_key.py").read_text(encoding="utf-8")
    m = re.search(r'PUBLIC_KEY_B64\s*=\s*"([^"]*)"', text)
    return m.group(1) if m else ""


def runtime_version():
    """目前執行環境（安裝檔）的版本；開發模式（直接跑 python app.py）回傳 None。"""
    return getattr(sys, "scs_runtime", None)


def code_source():
    """目前執行的程式碼來源：bundled 安裝版 / update 更新包 / dev 開發模式。"""
    return getattr(sys, "scs_code_source", "dev")


# ---------- 簽章 ----------

def _verify_sig(manifest_bytes, sig_b64, public_key_b64):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    if not public_key_b64:
        raise UpdateError("程式沒有內建開發端公鑰，無法驗證更新包")
    try:
        pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key_b64))
        pub.verify(base64.b64decode(sig_b64), manifest_bytes)
    except (InvalidSignature, ValueError):
        raise UpdateError("更新包的簽章不符：不是開發端發布的，或檔案被改過")


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _safe_name(name):
    p = PurePosixPath(name)
    if p.is_absolute() or ".." in p.parts or "\\" in name or not p.parts:
        raise UpdateError(f"更新包內有不安全的路徑：{name}")
    if p.parts[0] not in INCLUDE_TOP and name not in INCLUDE_FILES:
        raise UpdateError(f"更新包內有不允許的檔案：{name}")
    return p


# ---------- 讀取與驗證 ----------

def verify_package(path, public_key_b64, current_version=None, runtime=None):
    """驗證更新包，回傳 manifest。有任何問題丟出 UpdateError（訊息可直接給使用者看）。"""
    try:
        zf = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile):
        raise UpdateError("這不是更新包檔案（無法開啟）")
    with zf:
        names = set(zf.namelist())
        if "manifest.json" not in names or "manifest.sig" not in names:
            raise UpdateError("這不是更新包檔案（缺少 manifest）")
        mbytes = zf.read("manifest.json")
        _verify_sig(mbytes, zf.read("manifest.sig").decode().strip(), public_key_b64)
        manifest = json.loads(mbytes)
        if manifest.get("type") != PACKAGE_TYPE:
            raise UpdateError("這不是程式更新包")
        files = manifest.get("files") or {}
        if not files or len(files) > MAX_FILES:
            raise UpdateError("更新包內容不正確")
        total = 0
        for name, digest in files.items():
            _safe_name(name)
            if name not in names:
                raise UpdateError(f"更新包缺少檔案：{name}")
            data = zf.read(name)
            total += len(data)
            if total > MAX_TOTAL_BYTES:
                raise UpdateError("更新包太大")
            if _sha256(data) != digest:
                raise UpdateError(f"檔案內容與簽章不符：{name}")
        for required in ("app.py", "scs/__init__.py", "scs/license_key.py"):
            if required not in files:
                raise UpdateError(f"更新包缺少必要檔案：{required}")
    new = parse_version(manifest.get("version"))
    if current_version is not None and new <= parse_version(current_version):
        raise UpdateError(f"更新包版本 {manifest['version']} 沒有比目前的 {current_version} 新")
    need_rt = int(manifest.get("min_runtime", 1))
    if runtime is not None and need_rt > runtime:
        raise UpdateError(f"這個更新需要新版安裝檔（執行環境 {need_rt}，目前 {runtime}），請下載完整安裝檔重新安裝")
    return manifest


def verify_installed(code_dir, public_key_b64):
    """驗證已解開的更新（每次啟動都做）。回傳 manifest；有問題回傳 None。"""
    d = Path(code_dir)
    try:
        mbytes = (d / "manifest.json").read_bytes()
        _verify_sig(mbytes, (d / "manifest.sig").read_text(encoding="ascii").strip(), public_key_b64)
        manifest = json.loads(mbytes)
        if manifest.get("type") != PACKAGE_TYPE:
            return None
        for name, digest in manifest["files"].items():
            _safe_name(name)
            if _sha256((d / name).read_bytes()) != digest:
                return None
        if version_of_code(d) != manifest["version"]:
            return None
        return manifest
    except (OSError, ValueError, KeyError, UpdateError):
        return None


# ---------- 安裝、選擇、移除 ----------

def updates_dir(data_dir):
    return Path(data_dir) / CODE_DIRNAME


def apply_package(path, data_dir, public_key_b64, current_version, runtime):
    """驗證並解開更新包到 <data_dir>/code/<版本>/；下次啟動生效。回傳 manifest。"""
    manifest = verify_package(path, public_key_b64, current_version, runtime)
    root = updates_dir(data_dir)
    root.mkdir(parents=True, exist_ok=True)
    final = root / manifest["version"]
    tmp = root / (manifest["version"] + ".tmp")
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir()
    with zipfile.ZipFile(path) as zf:
        for name in manifest["files"]:
            target = tmp / _safe_name(name)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(zf.read(name))
        (tmp / "manifest.json").write_bytes(zf.read("manifest.json"))
        (tmp / "manifest.sig").write_bytes(zf.read("manifest.sig"))
    if verify_installed(tmp, public_key_b64) is None:
        shutil.rmtree(tmp, ignore_errors=True)
        raise UpdateError("解開後驗證失敗，已取消更新")
    if final.exists():
        shutil.rmtree(final)
    tmp.rename(final)
    return manifest


def installed_updates(data_dir, public_key_b64=None):
    """[(版本字串, 資料夾, 是否通過驗證)]，由新到舊。"""
    root = updates_dir(data_dir)
    out = []
    if root.exists():
        for d in root.iterdir():
            if d.is_dir() and not d.name.endswith(".tmp"):
                try:
                    parse_version(d.name)
                except UpdateError:
                    continue
                ok = verify_installed(d, public_key_b64) is not None if public_key_b64 is not None else None
                out.append((d.name, d, ok))
    return sorted(out, key=lambda x: parse_version(x[0]), reverse=True)


def remove_updates(data_dir):
    """移除所有已匯入的更新包，下次啟動回到安裝時的版本。"""
    root = updates_dir(data_dir)
    if root.exists():
        shutil.rmtree(root)


def choose_code_dir(bundled_dir, data_dir, public_key_b64, runtime):
    """啟動時挑選要執行的程式碼：已驗證、執行環境相容、版本最新的那一份。

    回傳 (資料夾, 版本, 來源 "bundled" / "update")。
    """
    best = (Path(bundled_dir), version_of_code(bundled_dir), "bundled")
    for ver, d, _ in installed_updates(data_dir):
        if parse_version(ver) <= parse_version(best[1]):
            continue
        m = verify_installed(d, public_key_b64)
        if m and int(m.get("min_runtime", 1)) <= runtime:
            best = (d, ver, "update")
            break
    return best


# ---------- 開發端：產生更新包 ----------

def collect_files(src_root):
    src = Path(src_root)
    files = {}
    for top in INCLUDE_TOP:
        for p in sorted((src / top).rglob("*")):
            if p.is_file() and not (set(p.relative_to(src).parts) & SKIP_PARTS) and p.suffix not in SKIP_SUFFIXES:
                files[p.relative_to(src).as_posix()] = p
    for name in INCLUDE_FILES:
        files[name] = src / name
    return files


def build_package(src_root, out_path, private_key, min_runtime, notes="", now=None):
    """把 src_root 的程式碼打包並簽章成更新包。回傳 manifest。"""
    files = collect_files(src_root)
    version = version_of_code(src_root)
    parse_version(version)
    manifest = {
        "type": PACKAGE_TYPE, "version": version, "min_runtime": int(min_runtime),
        "created_at": (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S"), "notes": notes,
        "files": {name: _sha256(p.read_bytes()) for name, p in files.items()},
    }
    mbytes = json.dumps(manifest, ensure_ascii=False, indent=1, sort_keys=True).encode("utf-8")
    sig = base64.b64encode(private_key.sign(mbytes)).decode()
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", mbytes)
        zf.writestr("manifest.sig", sig)
        for name, p in files.items():
            zf.write(p, name)
    return manifest
