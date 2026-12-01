# 音樂教室上課點名系統

規劃文件：[docs/系統規劃.md](docs/系統規劃.md)

## 目前進度

| 部分 | 狀態 |
|---|---|
| 核心層 `scs/`（資料庫、登入權限、稽核日誌、授權、繳費堂數、排課、簽到、請假、每日核對） | ✅ 完成 |
| 報表 `scs/reports/`（月度摘要、月報、老師週行程）＋ PDF 輸出 | ✅ 完成 |
| 畫面 `ui/`（首頁、日／週／月曆、簽到、請假調課、學生、老師、報表、設定、系統管理、21:00 核對） | ✅ v0.2 |
| 三級角色（最高管理員／管理員／職員），月報不呈現最高管理員的操作 | ✅ v0.2 |
| 資料移植模板 `templates/` | ⏳ 移植時提供 |
| Windows 安裝檔（PyInstaller ＋ Inno Setup，GitHub Actions 自動建置） | ✅ 試作版 |
| 資料庫整庫加密（SQLCipher）、程式碼簽章 | ⏳ 交付前處理 |

## 安裝

### Windows 11：用安裝檔（門市與測試用）

1. 下載 `SCS-Setup-<版本>.exe`（GitHub 專案的 **Releases** 頁面，見下方「產生安裝檔」）
2. 直接執行。不需要系統管理員權限，會安裝到 `%LOCALAPPDATA%\Programs\SCS`，並建立開始功能表與桌面捷徑
3. 安裝檔目前沒有程式碼簽章，Windows 可能顯示「Windows 已保護您的電腦」：按 **其他資訊 → 仍要執行**
4. 第一次開啟時設定最高管理員，然後到「系統管理 → 授權 → 匯入授權檔」

資料庫在 `%LOCALAPPDATA%\SCS\scs.db`，錯誤紀錄在同一個資料夾的 `error.log`。
**升級新版直接執行新的安裝檔即可；解除安裝也不會刪除資料庫。**

### 產生安裝檔

安裝檔必須在 Windows 上產生（PyInstaller 無法在 Linux 產生 Windows 程式）。有兩種方式：

**A. GitHub Actions（推薦，可從網路下載）**：把專案推到 GitHub（建議設為 Private），然後

```bash
git tag v0.1.0
git push origin v0.1.0
```

約 10 分鐘後，GitHub 專案的 **Releases** 頁面就會出現 `SCS-Setup-0.1.0.exe`，任何電腦登入 GitHub 後都可以下載。
也可以在 **Actions → Windows 安裝檔 → Run workflow** 只建置不發布，安裝檔在該次執行的 Artifacts。
版本號在 `scs/__init__.py` 的 `__version__`，發布新版前記得一起改。

**B. 在自己的 Windows 電腦上**：

```powershell
winget install Python.Python.3.13
winget install JRSoftware.InnoSetup
powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1
```

產出 `dist\SCS-Setup-<版本>.exe`。打包前會先跑自動測試；只打包 `app.py` 用到的程式，
`tools\`（授權簽發工具）不會被包進安裝檔，腳本也會檢查這點。

### Windows 11：直接用 Python 執行（開發用）

```powershell
py -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python app.py
```

### Ubuntu（開發機）

```bash
sudo apt install python3.14-venv
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## 啟動

```bash
.venv/bin/python app.py
```

第一次啟動會要求建立唯一的最高管理員帳號。資料庫預設在 `~/.local/share/scs/scs.db`，可用 `--db 路徑` 指定。

### 展示資料（試用用，假資料）

```bash
.venv/bin/python tools/seed_demo.py --db demo/demo.db
.venv/bin/python app.py --db demo/demo.db
```

展示帳號寫在 `tools/seed_demo.py` 開頭的說明中。

## 執行測試

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests -t . -v
```

（核心層只需要 `cryptography`，系統內建的 Python 即可跑測試。）

## 授權（開發端）

完整說明見 `python tools/license_tool.py --help`。私鑰與簽發紀錄放在開發端電腦的 `~/.scs/`，**不可**放進交付給門市的安裝包；私鑰遺失就無法再續約或撤銷，請備份。

```bash
python tools/license_tool.py genkey                      # 第一次：產生金鑰
python tools/license_tool.py set-url https://example.github.io/scs/revocation.txt   # 撤銷清單網址
python tools/license_tool.py issue --customer 門市名稱 --machine <機器碼>   # 不限期，直到撤銷
python tools/license_tool.py list
python tools/license_tool.py revoke <授權編號> --reason 合約終止
python tools/license_tool.py publish-crl --out revocation.txt   # 產生後上傳到 set-url 的網址
```

門市在「系統管理 → 授權」可看到機器碼、匯入授權檔、查看撤銷清單下載狀態。授權預設不限期，只有開發端撤銷（並發布撤銷清單）後才會失效；未匯入有效授權或被撤銷時，系統為唯讀模式。
