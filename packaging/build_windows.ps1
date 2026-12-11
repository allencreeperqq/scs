# 在 Windows 上產生安裝檔 dist\DreamON-Setup-<版本>.exe
#
# 需要：Python 3.12 或 3.13（python.org 安裝，勾選 Add to PATH）、Inno Setup 6
#   winget install Python.Python.3.13
#   winget install JRSoftware.InnoSetup
# 執行（在專案資料夾）：
#   powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1
# GitHub Actions 也是呼叫這支腳本（.github\workflows\windows-installer.yml）。
param(
    [string]$Python = "python",
    [switch]$SkipTests
)
$ErrorActionPreference = "Stop"
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

function Step($msg) { Write-Host "`n==> $msg" -ForegroundColor Cyan }
function Check($what) { if ($LASTEXITCODE -ne 0) { throw "$what 失敗（exit $LASTEXITCODE）" } }

$Version = (Select-String -Path "scs\__init__.py" -Pattern '__version__ = "(.+)"').Matches[0].Groups[1].Value
Step "版本 $Version"

Step "建立打包用虛擬環境 .venv-build"
& $Python -m venv .venv-build; Check "建立虛擬環境"
$Py = Join-Path $Root ".venv-build\Scripts\python.exe"
& $Py -m pip install --upgrade pip --quiet; Check "更新 pip"
# 只裝 PySide6-Essentials（不需要 WebEngine 等大型模組），安裝檔較小
& $Py -m pip install --quiet "PySide6-Essentials>=6.7" "cryptography>=42" "pyinstaller>=6.10" "pefile>=2023.2"; Check "安裝套件"

if (-not $SkipTests) {
    Step "執行自動測試"
    $env:QT_QPA_PLATFORM = "offscreen"
    & $Py -m unittest discover -s tests -t . ; Check "自動測試"
    Remove-Item Env:QT_QPA_PLATFORM
}

Step "PyInstaller 打包 → dist\SCS"
if (Test-Path "dist\SCS") { Remove-Item -Recurse -Force "dist\SCS" }
& $Py -m PyInstaller --noconfirm --clean packaging\scs.spec; Check "PyInstaller"
foreach ($bad in "dist\SCS\_internal\tools", "dist\SCS\_internal\code\tools", "dist\SCS\_internal\code\tests") {
    if (Test-Path $bad) { throw "打包結果含有 $bad（授權工具／測試），停止" }
}
if (-not (Test-Path "dist\SCS\_internal\code\scs\updater.py")) { throw "打包結果缺少程式碼資料夾 _internal\code" }

Step "檢查依賴：每個 DLL 都要在安裝檔裡，或是乾淨的 Windows 本來就有（Visual C++ 執行階段一定要內附）"
& $Py tools\check_bundle.py dist\SCS; Check "依賴檢查"

Step "用打包好的 SCS.exe 跑自我檢查（字型、DPAPI、登錄檔、PDF 加密、備份加密、HTTPS）"
$Report = Join-Path $env:TEMP "scs-selfcheck.json"
if (Test-Path $Report) { Remove-Item $Report }
$proc = Start-Process -FilePath "dist\SCS\SCS.exe" -ArgumentList @("--selfcheck", "`"$Report`"") -Wait -PassThru
if (Test-Path $Report) {
    $r = Get-Content $Report -Raw -Encoding UTF8 | ConvertFrom-Json
    foreach ($c in $r.results) { Write-Host ("  " + $(if ($c.ok) { "✔" } else { "✘" }) + " " + $c.check + "：" + $c.detail) }
    foreach ($c in ($r.results | Where-Object { -not $_.ok })) { Write-Host $c.trace }
} else { Write-Host "沒有產生自我檢查報告" }
if ($proc.ExitCode -ne 0) { throw "打包後的 SCS.exe 自我檢查失敗（exit $($proc.ExitCode)）" }

Step "準備繁體中文安裝畫面（Inno Setup 內建優先，沒有才下載）"
$Isl = "packaging\ChineseTraditional.isl"
if (-not (Test-Path $Isl)) {
    try {
        Invoke-WebRequest -UseBasicParsing -OutFile $Isl `
            "https://raw.githubusercontent.com/jrsoftware/issrc/main/Files/Languages/ChineseTraditional.isl"
    } catch { Write-Warning "無法下載中文語系檔，安裝畫面將是英文：$_" }
}

Step "Inno Setup 產生安裝檔"
$Iscc = @(
    (Get-Command ISCC.exe -ErrorAction SilentlyContinue | ForEach-Object Source),
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
) | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
if (-not $Iscc) { throw "找不到 Inno Setup（ISCC.exe）。請先執行：winget install JRSoftware.InnoSetup" }
& $Iscc "/DAppVersion=$Version" "packaging\installer.iss"; Check "Inno Setup"

$Out = "dist\DreamON-Setup-$Version.exe"
$Hash = (Get-FileHash $Out -Algorithm SHA256).Hash
Step "完成：$Out"
Write-Host "大小：$([math]::Round((Get-Item $Out).Length / 1MB, 1)) MB"
Write-Host "SHA256：$Hash"
Set-Content -Path "$Out.sha256" -Value "$Hash  DreamON-Setup-$Version.exe" -Encoding ascii
