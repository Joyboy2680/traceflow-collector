; TraceFlow Collector — Windows 1-Click Installer (Inno Setup 6)
; ติดตั้งง่ายไม่ต้องใช้สิทธิ์ Admin (ลงใน %LOCALAPPDATA%\Programs\TraceFlow Collector)
; พร้อมสร้างไอคอน Desktop + Start Menu + ถอนการติดตั้งได้สะอาด

#define MyAppName "TraceFlow Collector"
#ifndef MyAppVersion
  #define MyAppVersion "2.5.2"
#endif
#define MyAppPublisher "TraceFlow"
#define MyAppExeName "TraceFlowCollector.exe"

[Setup]
AppId={{8F3E9C42-4B7A-4D81-9A2E-6C1F8B0E2510}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} v{#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
DisableProgramGroupPage=yes
OutputDir=..
OutputBaseFilename=TraceFlowCollector-Setup-v{#MyAppVersion}
SetupIconFile=..\assets\icon.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName} v{#MyAppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a Desktop shortcut (สร้างไอคอนบนหน้าจอ Desktop)"; GroupDescription: "Shortcuts:"

[Files]
Source: "..\dist\TraceFlowCollector\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"
Name: "{group}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Launch {#MyAppName} now (เปิดโปรแกรมทันที)"; Flags: nowait postinstall skipifsilent
