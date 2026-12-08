; Inno Setup 6 script for 牙科助理智慧排班系統 (Offline Windows Installer)

[Setup]
AppId={{8E9A3F4B-7D1C-4A6E-9B2D-3F5A1C8E4B20}
AppName=牙科助理智慧排班系統
AppVersion=1.4.1
AppVerName=牙科助理智慧排班系統 v1.4.1
AppPublisher=佳禾牙醫診所
AppPublisherURL=https://www.jhdc.tw/
AppSupportURL=https://www.jhdc.tw/
DefaultDirName={autopf}\DentalAssistantScheduler
DefaultGroupName=牙科助理智慧排班系統
DisableProgramGroupPage=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\..\dist\installer
OutputBaseFilename=牙科助理排版安裝檔_v1.4.1
SetupIconFile=..\..\assets\app_icon.ico
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
Uninstallable=yes
UninstallDisplayName=牙科助理智慧排班系統
UninstallDisplayIcon={app}\DentalScheduler.exe
VersionInfoVersion=1.4.1.0
VersionInfoCompany=佳禾牙醫診所
VersionInfoProductName=牙科助理智慧排班系統
VersionInfoDescription=牙科助理智慧排班系統離線安裝程式

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "在桌面建立「牙科助理智慧排班系統 v1.4.1」啟動圖示 (Create Desktop Icon)"; GroupDescription: "附加捷徑 (Additional Shortcuts):"

[Dirs]
Name: "{app}\data"; Permissions: users-modify

[Files]
Source: "..\..\dist\DentalScheduler\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\牙科助理智慧排班系統\牙科助理智慧排班系統"; Filename: "{app}\DentalScheduler.exe"
Name: "{autoprograms}\牙科助理智慧排班系統\解除安裝 牙科助理智慧排班系統"; Filename: "{uninstallexe}"
Name: "{autodesktop}\牙科助理智慧排班系統 v1.4.1"; Filename: "{app}\DentalScheduler.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\DentalScheduler.exe"; Description: "立即啟動 牙科助理智慧排班系統"; Flags: nowait postinstall skipifsilent
