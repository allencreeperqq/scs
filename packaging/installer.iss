; Inno Setup 安裝檔設定：把 PyInstaller 產生的 dist\SCS\ 包成 SSMC-Setup-<版本>.exe
;   ISCC.exe /DAppVersion=0.1.0 packaging\installer.iss
;
; ・安裝到使用者自己的資料夾（%LOCALAPPDATA%\Programs\SCS），不需要系統管理員權限
; ・資料庫在 %LOCALAPPDATA%\SCS\scs.db，「不在」安裝資料夾裡：
;   解除安裝或升級新版都不會刪除資料
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#define AppName "Student system of Music center"
#define OldAppName "音樂教室點名系統"
#define OldAppName2 "DreamON Class system"

[Setup]
AppId={{8C1B7E2A-4F7D-4E7B-9C51-5A3D2E6B9F10}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=SSMC
DefaultDirName={localappdata}\Programs\SCS
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=SSMC-Setup-{#AppVersion}
SetupIconFile=..\ui\assets\scs.ico
UninstallDisplayIcon={app}\SCS.exe
UninstallDisplayName={#AppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
CloseApplications=yes
; 安裝後通知檔案總管重新整理圖示（換圖示後桌面捷徑才會馬上顯示新圖示）
ChangesAssociations=yes
ShowLanguageDialog=auto

[Languages]
#if FileExists(AddBackslash(CompilerPath) + "Languages\ChineseTraditional.isl")
Name: "zh"; MessagesFile: "compiler:Languages\ChineseTraditional.isl"
#elif FileExists(AddBackslash(SourcePath) + "ChineseTraditional.isl")
Name: "zh"; MessagesFile: "ChineseTraditional.isl"
#else
  #pragma warning "找不到繁體中文語系檔，安裝畫面將是英文"
#endif
Name: "en"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "建立桌面捷徑"; GroupDescription: "捷徑："
Name: "simicon"; Description: "建立「模擬資料」桌面捷徑（測試用）"; GroupDescription: "捷徑："; Flags: unchecked

[InstallDelete]
; 舊名稱（音樂教室點名系統）的捷徑，改名後移除
Type: filesandordirs; Name: "{autoprograms}\{#OldAppName}"
Type: files; Name: "{autodesktop}\{#OldAppName}.lnk"
Type: files; Name: "{autodesktop}\{#OldAppName}（模擬資料）.lnk"
; v1.1.1 改名 SSMC：移除舊名 DreamON Class system 的捷徑
Type: filesandordirs; Name: "{autoprograms}\{#OldAppName2}"
Type: files; Name: "{autodesktop}\{#OldAppName2}.lnk"
Type: files; Name: "{autodesktop}\{#OldAppName2}（模擬資料）.lnk"
; 捷徑圖示檔（檔名含版本，避免 Windows 圖示快取沿用舊圖示）
Type: files; Name: "{app}\ssmc-*.ico"

[Files]
Source: "..\dist\SCS\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\ui\assets\scs.ico"; DestDir: "{app}"; DestName: "ssmc-{#AppVersion}.ico"; Flags: ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\SCS.exe"; IconFilename: "{app}\ssmc-{#AppVersion}.ico"
Name: "{group}\{#AppName}（模擬資料）"; Filename: "{app}\SCS.exe"; Parameters: "--simulate"; IconFilename: "{app}\ssmc-{#AppVersion}.ico"; Comment: "1000 位學生的模擬資料，每次開啟重新產生，不影響正式資料"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\SCS.exe"; IconFilename: "{app}\ssmc-{#AppVersion}.ico"; Tasks: desktopicon
Name: "{autodesktop}\{#AppName}（模擬資料）"; Filename: "{app}\SCS.exe"; Parameters: "--simulate"; IconFilename: "{app}\ssmc-{#AppVersion}.ico"; Tasks: simicon

[Run]
Filename: "{app}\SCS.exe"; Description: "立即開啟{#AppName}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; 程式更新時自動改名的捷徑（ui/shortcuts.py）也一併移除
Type: files; Name: "{autodesktop}\{#AppName}.lnk"
Type: files; Name: "{autodesktop}\{#AppName}（模擬資料）.lnk"
Type: filesandordirs; Name: "{autoprograms}\{#AppName}"
