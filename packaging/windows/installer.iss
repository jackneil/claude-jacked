; Per-user Inno Setup installer for Claude Jacked (zero UAC elevation required).
; Invoked by build_windows.ps1 with /DAppVersion=... /DSourceDir=... /DOutputDir=...

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\..\dist\win-stage"
#endif
#ifndef OutputDir
  #define OutputDir "..\..\dist"
#endif

[Setup]
AppId={{9B4C7D2E-5E31-4C9E-A8A4-3D891F2E6A10}
AppName=Jacked
AppVersion={#AppVersion}
AppPublisher=JackMD LLC
AppPublisherURL=https://github.com/jackneil/claude-jacked
AppSupportURL=https://github.com/jackneil/claude-jacked/issues
DefaultDirName={localappdata}\Jacked
DefaultGroupName=Jacked
PrivilegesRequired=lowest
; Inno 6.7 and later refuse junctions that a normal user made, for Setup and for
; every process it starts. Jacked would keep that for good and lose Codex, which
; installs behind such junctions. Setup asks for no elevation, so it runs as that user.
RedirectionGuard=no
DisableProgramGroupPage=yes
ChangesEnvironment=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#OutputDir}
OutputBaseFilename=Jacked-Setup
SetupIconFile={#SourceDir}\Jacked.ico
UninstallDisplayIcon={app}\bin\jackedw.exe
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no

[Files]
Source: "{#SourceDir}\bin\jacked.exe"; DestDir: "{app}\bin"; Flags: ignoreversion restartreplace
Source: "{#SourceDir}\bin\jackedw.exe"; DestDir: "{app}\bin"; Flags: ignoreversion restartreplace
Source: "{#SourceDir}\current.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceDir}\versions\*"; DestDir: "{app}\versions"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Jacked"; Filename: "{app}\bin\jackedw.exe"; WorkingDir: "{app}"

[Run]
Filename: "{app}\bin\jacked.exe"; Parameters: "install --force"; StatusMsg: "Configuring jacked service and hooks..."; Flags: runhidden waituntilterminated skipifsilent
Filename: "{app}\bin\jacked.exe"; Parameters: "install --force"; StatusMsg: "Configuring jacked service and hooks..."; Flags: runhidden waituntilterminated; Check: WizardSilent
Filename: "{app}\bin\jackedw.exe"; Description: "Launch Jacked tray service"; Flags: nowait postinstall skipifsilent

[Code]
procedure AddUserPathEntry(const NewEntry: string);
var
  CurrentPath, NormalizedNew, WrappedCurrent, WrappedEntry: string;
begin
  if not RegQueryStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', CurrentPath) then
    CurrentPath := '';
  NormalizedNew := RemoveBackslashUnlessRoot(NewEntry);
  WrappedCurrent := ';' + Lowercase(CurrentPath) + ';';
  WrappedEntry := ';' + Lowercase(NormalizedNew) + ';';
  if Pos(WrappedEntry, WrappedCurrent) > 0 then
    exit;
  if CurrentPath = '' then
    CurrentPath := NormalizedNew
  else if CurrentPath[Length(CurrentPath)] = ';' then
    CurrentPath := CurrentPath + NormalizedNew
  else
    CurrentPath := CurrentPath + ';' + NormalizedNew;
  RegWriteExpandStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', CurrentPath);
end;

procedure RemoveUserPathEntry(const TargetEntry: string);
var
  CurrentPath, NormalizedTarget, LowerTarget: string;
  Parts: TArrayOfString;
  Kept: string;
  I, P: Integer;
begin
  if not RegQueryStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', CurrentPath) then
    exit;
  NormalizedTarget := RemoveBackslashUnlessRoot(TargetEntry);
  LowerTarget := Lowercase(NormalizedTarget);
  SetArrayLength(Parts, 0);
  while CurrentPath <> '' do
  begin
    P := Pos(';', CurrentPath);
    if P = 0 then
    begin
      SetArrayLength(Parts, GetArrayLength(Parts) + 1);
      Parts[GetArrayLength(Parts) - 1] := CurrentPath;
      CurrentPath := '';
    end
    else
    begin
      SetArrayLength(Parts, GetArrayLength(Parts) + 1);
      Parts[GetArrayLength(Parts) - 1] := Copy(CurrentPath, 1, P - 1);
      Delete(CurrentPath, 1, P);
    end;
  end;
  Kept := '';
  for I := 0 to GetArrayLength(Parts) - 1 do
  begin
    if (Parts[I] <> '') and (Lowercase(RemoveBackslashUnlessRoot(Parts[I])) <> LowerTarget) then
    begin
      if Kept <> '' then Kept := Kept + ';';
      Kept := Kept + Parts[I];
    end;
  end;
  RegWriteExpandStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', Kept);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    AddUserPathEntry(ExpandConstant('{app}\bin'));
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ResultCode: Integer;
begin
  if CurUninstallStep = usUninstall then
  begin
    Exec(ExpandConstant('{app}\bin\jacked.exe'), 'service stop', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    Exec(ExpandConstant('{app}\bin\jacked.exe'), 'service uninstall', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    RemoveUserPathEntry(ExpandConstant('{app}\bin'));
  end;
end;
