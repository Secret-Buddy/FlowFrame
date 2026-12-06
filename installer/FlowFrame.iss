; FlowFrame installer (Inno Setup 6). Build with installer\build.ps1, which first makes build\dist\FlowFrame.
; Installs per user (no admin needed) into %LOCALAPPDATA%\Programs\FlowFrame, like most modern apps.

#define AppName "FlowFrame"
#define AppVersion "1.1.0"
#define AppExe "FlowFrame.exe"

[Setup]
AppId={{8F3A4C2E-5B1D-4E7A-9C6F-2D8B1E0A7F43}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppName}
AppComments=Smooth video player with motion interpolation
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
OutputDir=Output
OutputBaseFilename=FlowFrame-Setup-{#AppVersion}
SetupIconFile=..\flowframe.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
Compression=lzma2/max
SolidCompression=yes
LZMANumBlockThreads=4
LZMAUseSeparateProcess=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
CloseApplications=yes
RestartApplications=no
ChangesAssociations=yes

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"
Name: "videoplayer"; Description: "Add FlowFrame to ""Open with"" and Windows Default apps"
Name: "autostart"; Description: "Start FlowFrame with Windows (runs quietly in the tray)"; Flags: unchecked

[Files]
Source: "build\dist\FlowFrame\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
Source: "..\runtime\*"; DestDir: "{app}\runtime"; Excludes: "__pycache__\*,*.pyc"; Flags: recursesubdirs ignoreversion
Source: "..\engine\*"; DestDir: "{app}\engine"; Excludes: "__pycache__\*,*.pyc"; Flags: recursesubdirs ignoreversion
Source: "..\flowframe.ico"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "FlowFrame"; ValueData: """{app}\{#AppExe}"" --tray"; Tasks: autostart

[Run]
Filename: "{app}\{#AppExe}"; Parameters: "--register"; StatusMsg: "Registering FlowFrame as a video player..."; Tasks: videoplayer; Flags: runhidden waituntilterminated
Filename: "{app}\{#AppExe}"; Description: "Open FlowFrame"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{app}\{#AppExe}"; Parameters: "--unregister"; RunOnceId: "Unregister"; Flags: runhidden waituntilterminated

[UninstallDelete]
; Python caches and the generated icon created while running
Type: filesandordirs; Name: "{app}\runtime"
Type: filesandordirs; Name: "{app}\engine"
Type: dirifempty; Name: "{app}"

[Code]
function RunValuePointsHere(): Boolean;
var
  V: String;
begin
  Result := RegQueryStringValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'FlowFrame', V) and
            (Pos(Lowercase(ExpandConstant('{app}')), Lowercase(V)) > 0);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
  begin
    { "Start with Windows" may have been switched on inside the app }
    if RunValuePointsHere() then
      RegDeleteValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'FlowFrame');
  end;
  if (CurUninstallStep = usPostUninstall) and not UninstallSilent then
  begin
    if MsgBox('Also delete your FlowFrame settings (profiles, theme, audio delay)?', mbConfirmation,
              MB_YESNO or MB_DEFBUTTON2) = IDYES then
      DelTree(ExpandConstant('{userappdata}\FlowFrame'), True, True, True);
  end;
end;
