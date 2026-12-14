# Student system of Music center（SSMC，音樂教室上課點名系統）

> v1.1.1 起由「DreamON Class system」改名為通用的 SSMC；門市名稱由授權金鑰決定，顯示在視窗標題與報表上。

規劃文件：[docs/系統規劃.md](docs/系統規劃.md)　修改紀錄：[CHANGELOG.md](CHANGELOG.md)

## 目前進度

| 部分 | 狀態 |
|---|---|
| 核心層 `scs/`（資料庫、登入權限、稽核日誌、授權、繳費堂數、排課、簽到、請假、每日核對） | ✅ 完成 |
| 報表 `scs/reports/`（月度摘要、月報、老師週行程）＋ PDF 輸出 | ✅ 完成 |
| 畫面 `ui/`（首頁、日／週／月曆、簽到、請假調課、學生、老師、報表、設定、系統管理、21:00 核對） | ✅ v0.2 |
| 三級角色（最高管理員／管理員／職員），月報不呈現最高管理員的操作 | ✅ v0.2 |
| 團室租借（練團室、租借者姓名電話、是否來練）、交接事項、報表剩餘堂數、每月自動匯出總表到 history | ✅ v0.3 |
| 模擬資料（1000 位學生、20 位老師、兩個月紀錄，開始選單「模擬資料」捷徑或 `--simulate`） | ✅ v0.3 |
| 月報 PDF 加密、拖曳調課、課堂異動必填原因、全店總覽與異常繳費標示 | ✅ v0.7 |
| 授權使用契約、開發者停止更新維護後仍可使用、報表密碼＝最高管理員密碼、設定頁線上更新、救援碼、時間鎖定自行解除 | ✅ v0.8 |
| 報表列印選項、老師顏色外框、同時段方塊重疊、今天標示、學生「休」、午夜模式、新增學生提醒、Enter 確定 | ✅ v0.4 |
| 開發端授權工具視窗版（`license_app/ssmc-license`，應用程式選單「SSMC 授權工具」） | ✅ v0.4 |
| 程式更新包（不必重新安裝，從「系統管理 → 授權」匯入）、改名 DreamON Class system（v1.1.1 再改名 SSMC）、新圖示 | ✅ v0.5 |
| 線上授權驗證（GitHub Pages）、自動備份還原、繳費沖銷、公休豁免、密碼重設檔、稽核指紋（審查報告修正，見 `docs/審查報告處理狀況.md`） | ✅ v0.6 |
| 資料庫整庫加密（SQLCipher）、安裝檔程式碼簽章 | ⏳ 下一階段 |
| 資料移植模板 `templates/` | ⏳ 移植時提供 |
| Windows 安裝檔（PyInstaller ＋ Inno Setup，GitHub Actions 自動建置） | ✅ 試作版 |

## 安裝

### Windows 11：用安裝檔（門市與測試用）

1. 下載 `SSMC-Setup-<版本>.exe`（GitHub 專案的 **Releases** 頁面，見下方「產生安裝檔」）
2. 直接執行。不需要系統管理員權限，會安裝到 `%LOCALAPPDATA%\Programs\SCS`，並建立開始功能表與桌面捷徑
3. 安裝檔目前沒有程式碼簽章，Windows 可能顯示「Windows 已保護您的電腦」：按 **其他資訊 → 仍要執行**
4. 第一次開啟時設定最高管理員，然後到「系統管理 → 授權」貼上開發者給的授權金鑰

資料庫在 `%LOCALAPPDATA%\SCS\scs.db`，錯誤紀錄在同一個資料夾的 `error.log`。
**升級新版直接執行新的安裝檔即可；解除安裝也不會刪除資料庫。**

### 更新程式（不必重新安裝）

**線上更新（v0.8 起）**：程式會自動連上 GitHub 檢查新版本。有新版時左側選單顯示「設定（有新版本）」，
**任何帳號**（職員、管理員、最高管理員；老闆出差時門市也能自己更新）到 **設定 → 程式更新** 按「下載並安裝更新」即可；會先自動備份資料庫（`%LOCALAPPDATA%\SCS\backups\`），程式重新開啟後就是新版本。

**沒有網路時**：從 `https://github.com/allencreeperqq/dreamon-updates/releases` 下載 `SSMC-Update-<版本>.scsupd`，
帶到門市電腦，到 **設定 → 程式更新 → 匯入更新包檔案…**（任何帳號都可以）。
更新後如果不穩定，同一處按「回復到安裝時的版本」。每次更新、回復都會記錄是誰操作的。

- 只接受開發端私鑰簽章的更新包；檔案被改過、版本比目前舊都會被拒絕
- 每次啟動都會再驗證一次，更新的檔案若被改過或無法執行，會自動退回安裝時的版本
- 「回復到安裝時的版本」可移除所有更新包
- 若更新需要新的執行環境（換了 Python／Qt 版本），會提示改下載完整安裝檔 `SSMC-Setup-<版本>.exe`
- 開發者停止更新維護後不能再更新（其他功能照常）；最高管理員還沒同意新版授權使用契約時也不能更新

**開發端發布更新**（私鑰只在開發機）。更新放在公開儲存庫 `allencreeperqq/dreamon-updates`（只放發布檔案，不放原始碼），
和授權用的 `dreamon-license` 分開。先照平常推 tag 讓 CI 在 `scs` 建好安裝檔，再執行：

```bash
.venv/bin/python tools/publish_update.py --notes "這次更新的說明" --publish
```

會產生並簽章 `SSMC-Update-<版本>.scsupd` 與 `update.txt`（更新資訊），連同 CI 建好的安裝檔一起發布成最新的 Release；
門市程式讀的是 `releases/latest/download/update.txt`。

### 產生安裝檔

安裝檔必須在 Windows 上產生（PyInstaller 無法在 Linux 產生 Windows 程式）。有兩種方式：

**A. GitHub Actions（推薦，可從網路下載）**：把專案推到 GitHub（建議設為 Private），然後

```bash
git tag v0.1.0
git push origin v0.1.0
```

約 10 分鐘後，GitHub 專案的 **Releases** 頁面就會出現 `SSMC-Setup-0.1.0.exe`，任何電腦登入 GitHub 後都可以下載。
也可以在 **Actions → Windows 安裝檔 → Run workflow** 只建置不發布，安裝檔在該次執行的 Artifacts。
版本號在 `scs/__init__.py` 的 `__version__`，發布新版前記得一起改。

**B. 在自己的 Windows 電腦上**：

```powershell
winget install Python.Python.3.13
winget install JRSoftware.InnoSetup
powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1
```

產出 `dist\SSMC-Setup-<版本>.exe`。打包前會先跑自動測試；只打包 `app.py` 用到的程式，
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

### 模擬資料（大量測試資料）

安裝後開始選單有「音樂教室點名系統（模擬資料）」；開發機可執行：

```bash
.venv/bin/python app.py --simulate
```

會在資料庫旁產生 `simulation.db`（每次開啟都重新產生，不影響正式資料）：1000 位學生（約 360 位在學，
其餘為舊生、只詢問、未繳費、已刪除）、20 位老師、8 間教室＋2 間練團室，從兩個月前一天一天模擬到現在。
每位學生的備註寫著他的「模擬情境」（例如：臨時請假、無故缺席扣堂、老師請假延長待核准、繳費過期作廢…）。
登入畫面會顯示模擬帳號密碼。

### 資料會保留多久？

**系統不會自動刪除任何資料，預設無限追加。**稽核紀錄為了防竄改設計成只能新增、不能刪改；刪除學生也只是封存。
以模擬資料實測（360 位在學學生、每週約 450 堂課）：資料庫每月約增加 **2.7 MB**（其中 2/3 是稽核紀錄），
一年約 35 MB、十年約 350 MB；月報產生約 0.4 秒。每月自動匯出的總表 PDF 約 0.75 MB。
以這個規模，一般電腦用十年以上都不需要清理。請定期把 `%LOCALAPPDATA%\SCS\` 整個資料夾（含 `scs.db` 與 `history`）備份到隨身碟或雲端。

### 每月自動總表

每過完一個月，第一次開程式（或程式開著跨月）時會自動把上個月的月報存到資料庫旁的 `history` 資料夾，
檔名例如 `2026年11月_總表.pdf`，用**最高管理員的登入密碼**加密（從 v0.7 升級時，最高管理員登入一次之前不會匯出，之後自動補做）。電腦關機好幾個月也會自動補齊。「報表」頁可以直接開啟這個資料夾。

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

## 線上授權驗證（維護狀態清單）

維護狀態清單（程式內部與授權工具舊稱「撤銷清單」）：`https://allencreeperqq.github.io/dreamon-license/revocation.txt`
（公開儲存庫 `allencreeperqq/dreamon-license`，本機副本在 `~/.scs/pages`）。門市程式每天只下載這個檔案並驗證開發者簽章，**不上傳任何資料**。

- 停止某門市的更新維護：授權工具選取授權 →「停止更新維護（選取的）」；全部門市：「全部停止更新維護…」。都會自動發布維護狀態清單。
  門市一天內下載到後，每次開啟程式顯示「開發者已經停止更新維護該系統，本軟體仍可正常使用」，按確定後**仍可使用全部功能**，
  只是不能再更新；設定頁的程式更新與最下方也用紅字註明
- 被標示停止更新維護的授權金鑰仍然有效：重灌後可以再輸入（契約第四條第五項）
- 連不上網路不影響使用（v0.8 起取消 14 天離線限制）
- 門市長期沒網路：用授權工具產生維護狀態清單檔，帶到門市「系統管理 → 授權 → 匯入維護狀態清單檔」
- 資料庫不可放在網路共用資料夾（SQLite WAL 模式不支援）

### 「偵測到電腦時間被調回」的唯讀鎖定：自行解除（契約第四條第七項）

電腦曾被設成錯誤的時間（例如未來的日期）又改回來，系統會以為時間被調回而變成唯讀。解除方式：

1. 先把電腦的日期與時間校正正確（Windows：設定 → 時間與語言 → 自動設定時間）
2. 重新開啟程式；如果已經恢復就完成了
3. 仍是唯讀時，用管理員或最高管理員登入，到 **首頁 → 系統狀態** 按 **「電腦時間已校正，解除鎖定」**，輸入自己的登入密碼

解除會留下稽核紀錄。電腦時間不能早於開發者最近一次發布維護狀態清單的時間，否則不能解除（請先校正時間）。

## 備份與還原

每天第一次開程式自動備份到 `%LOCALAPPDATA%\SCS\backups\daily\`（保留 30 份）。建議在
「系統管理 → 備份與還原 → 設定第二個備份位置」選隨身碟或外接硬碟。還原需要最高管理員密碼。

**第二個備份位置是加密檔（v1.0 起）**：檔名 `scs_每日_日期.db.enc`。在同一台電腦還原不需要額外密碼；
電腦壞掉、在新電腦還原時：先安裝並建立最高管理員 → 設定第二個備份位置（或把隨身碟插上）→「系統管理 → 備份與還原」
選那份 `.db.enc` → 輸入**做備份當時**最高管理員的登入密碼。最高管理員改密碼後，之前的加密備份仍要用舊密碼。

**安全警示（紅色）**：開程式時若發現稽核紀錄被刪掉幾筆、整條被重算，或程式被換回較舊的版本，畫面上方會顯示紅色警示並寫入稽核紀錄。
正常的「還原備份」「回復到安裝時的版本」不會誤報。

## 最高管理員忘記密碼

**救援碼（自己重設，v0.8.1 起）**：建立最高管理員時系統會顯示一組救援碼（例如 `ABCDE-FGH23-JKLMN-PQRS4`），請抄在紙上和電腦分開保管
（從舊版升級的電腦，最高管理員下次登入時產生）。忘記密碼時，在登入畫面按「忘記最高管理員密碼？」→「用救援碼」，
輸入救援碼與新密碼即可。用過的救援碼會作廢並馬上換一組新的；最高管理員也可在「系統管理 → 授權」重新產生。
資料庫只存救援碼的雜湊；連續輸錯 5 次後每次要等越來越久。

**救援碼也遺失、或忘記其他帳號密碼：開發者備援帳號（v1.1.0）**：
1. 門市在登入畫面的帳號輸入 `ssmc`、按登入，視窗會顯示本機機器碼，傳給開發者
2. 開發者確認身分後，用授權工具「產生開發者備援金鑰」（或 `python tools/license_tool.py support --machine <機器碼>`），
   金鑰只能在那台電腦用、預設 24 小時內有效、只能用一次
3. 門市貼上金鑰 → 帳號救援選單：可以修改任何帳號（含最高管理員）的登入帳號與密碼，同時重新啟用帳號、解除登入鎖定

每個動作都寫進稽核紀錄與月報摘要。資料庫裡沒有萬用密碼；金鑰是開發者私鑰的簽章，原始碼公開也偽造不了。

以任何方式重設密碼後，以前加密的報表 PDF 仍要用當時的密碼打開。

## 授權（開發端）

**授權金鑰（v1.1.0 起）**：
1. 授權工具「＋ 產生授權金鑰」→ 輸入門市名稱（例如「某某音樂教室 本店」）→ 複製金鑰
2. 把**門市名稱＋金鑰**一起傳給門市（只發給有付費的門市）
3. 門市第一次開程式（建立最高管理員的畫面）輸入門市名稱與金鑰；之後也可由最高管理員在「系統管理 → 授權」輸入。
   不需要網路，永久有效、**不綁電腦**：換電腦或重灌後輸入同一組即可

金鑰綁定門市名稱（v1.1.1 起；空白、全形半形、英文大小寫不影響），門市名稱會顯示在視窗標題、登入畫面與所有報表最上面，
所以金鑰外流的話，別家店的報表也會印著這家的名稱。

**v1.1.3 起只接受門市授權金鑰**：v1.0.x 的授權檔、雲端授權與 v1.1.0 綁機器碼的授權金鑰全部停用，
更新後是唯讀模式，最高管理員輸入新的門市名稱＋授權金鑰就恢復（資料都在）。授權工具裡的舊授權顯示「已停用（舊制）」。

**視窗版（推薦）**：應用程式選單「SSMC 授權工具」，或執行 `license_app/ssmc-license`。
產生授權金鑰、查看金鑰、停止／恢復更新維護（單一門市或全部）、產生開發者備援金鑰。重新打包：

```bash
.venv/bin/pyinstaller --noconfirm --onefile --windowed --name ssmc-license --add-data "$PWD/ui/assets/scs.png:ui/assets" --paths . --hidden-import scs.license --hidden-import scs.license_key --hidden-import scs.keycode --hidden-import scs.support --distpath license_app tools/license_gui.py
```

**指令版**：

完整說明見 `python tools/license_tool.py --help`。私鑰與簽發紀錄放在開發端電腦的 `~/.scs/`，**不可**放進交付給門市的安裝包；私鑰遺失就無法再續約或撤銷，請備份。

```bash
python tools/license_tool.py genkey                      # 第一次：產生金鑰
python tools/license_tool.py set-url https://example.github.io/scs/revocation.txt   # 撤銷清單網址
python tools/license_tool.py issue --customer 門市名稱   # 印出授權金鑰（永久、綁門市名稱）
python tools/license_tool.py list
python tools/license_tool.py revoke <授權編號> --reason 合約終止   # 某一家停止更新維護
python tools/license_tool.py end-all                     # 全部停止更新維護（resume-all 取消）
python tools/license_tool.py publish-crl --push          # 發布維護狀態清單到 GitHub Pages
python tools/license_tool.py support --machine <機器碼>   # 開發者備援金鑰（門市忘記帳號密碼）
```

門市在「系統管理 → 授權」可輸入門市名稱＋授權金鑰、查看維護狀態清單下載狀態。授權永久有效，開發者標示停止更新維護（並發布清單）後不能再更新，但仍可正常使用；還沒輸入有效的授權金鑰時，系統為唯讀模式。

## 授權使用契約

建立最高管理員後會先跳出「Student system of Music center（SSMC）軟體授權使用契約」，要同意才能繼續；內容在 `scs/agreement.py`
，和 `docs/授權使用契約.md` 一字不差（測試會檢查）。修改內容時兩邊一起改，並把 `VERSION` 換成新代號：
最高管理員下次登入時會看到新版；第一次就不同意會關閉程式，改版時不同意則可繼續使用目前版本，但同意之前不能安裝程式更新（契約第九條）。
