; Kich ban bo cai (Inno Setup). tools\build.py goi file nay sau khi da co dist\Poptimizer

#define AppName "Poptimizer"
#ifndef AppVer
  #define AppVer "0.0.0"
#endif

[Setup]
SourceDir=..
AppName={#AppName}
AppVersion={#AppVer}
AppPublisher=Long
DefaultDirName={autopf}\{#AppName}
DisableProgramGroupPage=yes
DisableDirPage=auto
OutputDir=Output
OutputBaseFilename=Poptimizer-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
SetupIconFile=src\poptimizer.ico
VersionInfoVersion={#AppVer}
UninstallDisplayIcon={app}\Poptimizer.exe
PrivilegesRequiredOverridesAllowed=dialog
PrivilegesRequired=lowest
CloseApplications=no

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "dist\Poptimizer\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Poptimizer"; Filename: "{app}\Poptimizer.exe"; AppUserModelID: "Long.Poptimizer"
Name: "{autodesktop}\Poptimizer"; Filename: "{app}\Poptimizer.exe"; AppUserModelID: "Long.Poptimizer"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "Poptimizer"; ValueData: """{app}\Poptimizer.exe"" --autostart"; Flags: uninsdeletevalue; Tasks: autostart

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"
Name: "autostart"; Description: "Start with Windows"

[Run]
Filename: "{app}\Poptimizer.exe"; Description: "Open Poptimizer"; Flags: nowait postinstall skipifsilent
; App tu cap nhat (updater.py): cai im lang xong thi mo lai
Filename: "{app}\Poptimizer.exe"; Flags: nowait runasoriginaluser; Check: IsSelfUpdate

[Code]
function IsSelfUpdate: Boolean;
begin
  Result := WizardSilent and (ExpandConstant('{param:relaunch|0}') = '1');
end;

procedure CurStepChanged(CurStep: TSetupStep);
var R: Integer;
begin
  if CurStep = ssInstall then begin
    Exec(ExpandConstant('{app}\Poptimizer.exe'), '--quit', '', SW_HIDE, ewWaitUntilTerminated, R);
    Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM Poptimizer.exe', '', SW_HIDE, ewWaitUntilTerminated, R);
    Sleep(800);
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var R: Integer;
begin
  if CurUninstallStep = usUninstall then begin
    Exec(ExpandConstant('{app}\Poptimizer.exe'), '--quit', '', SW_HIDE, ewWaitUntilTerminated, R);
    Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM Poptimizer.exe', '', SW_HIDE, ewWaitUntilTerminated, R);
    Exec(ExpandConstant('{app}\Poptimizer.exe'), '--restore', '', SW_HIDE, ewWaitUntilTerminated, R);
    RegDeleteValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', 'Poptimizer');
  end;
end;
