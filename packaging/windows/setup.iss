; Setup program of SDR box for Windows (docs/windows.md), compiled by build.ps1:
;   ISCC /DVersion=1.2.3 /DStage=<folder with the content of the zip> setup.iss
;
; It installs for the person who runs it, without administrator rights, into
; %LOCALAPPDATA%\Programs\sdrbox. Everything personal is in %LOCALAPPDATA%\sdrbox:
; an update leaves it alone, and so does the uninstaller unless told otherwise.

#define Name "SDR box"
#define Numbers Pos("-", Version) ? Copy(Version, 1, Pos("-", Version) - 1) : Version
#define Page "https://github.com/fantuznet/sdr-revival"

[Setup]
AppId={{0AA13F0F-DEA2-403C-AFA8-7C88C9A06091}
AppName={#Name}
AppVersion={#Version}
AppVerName={#Name} {#Version}
AppPublisher=SDR box project
AppPublisherURL={#Page}
AppSupportURL={#Page}/issues
AppUpdatesURL={#Page}/releases
VersionInfoVersion={#Numbers}
PrivilegesRequired=lowest
DefaultDirName={autopf}\sdrbox
DefaultGroupName={#Name}
DisableProgramGroupPage=yes
DisableDirPage=auto
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
WizardStyle=modern
SetupIconFile=sdrbox.ico
UninstallDisplayIcon={app}\sdrbox.ico
UninstallDisplayName={#Name}
OutputBaseFilename=sdrbox-windows-x64-{#Version}-setup
Compression=lzma2/normal
SolidCompression=yes
LZMAUseSeparateProcess=yes
LZMANumBlockThreads=4
SetupLogging=yes
; What goes online by itself (docs/privacy.md); a task below turns it off.
InfoBeforeFile=online.txt
; A dashboard that runs while it is updated is closed first, with its decoders.
CloseApplications=force
CloseApplicationsFilter=*.exe,*.dll,*.pyd
RestartApplications=no

[Tasks]
Name: desktop; Description: "Put the dashboard on the desktop"; Flags: unchecked
Name: signin; Description: "Start the dashboard when I sign in to Windows"; Flags: unchecked
Name: offline; Description: "Nothing goes online by itself (no weather, maps or orbits of satellites)"; GroupDescription: "Privacy:"; Flags: unchecked

[InstallDelete]
; The parts of the version that is being replaced. Nothing personal is in them.
Type: filesandordirs; Name: "{app}\python"; Check: Updating
Type: filesandordirs; Name: "{app}\app"; Check: Updating
Type: filesandordirs; Name: "{app}\bin"; Check: Updating

[Files]
Source: "{#Stage}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "installed.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "sdrbox.ico"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\SDR box dashboard"; Filename: "{app}\sdrbox-dashboard.cmd"; WorkingDir: "{app}"; IconFilename: "{app}\sdrbox.ico"; Comment: "Starts the stations and shows the dashboard"
Name: "{group}\Radio drivers"; Filename: "{app}\radio-drivers.cmd"; WorkingDir: "{app}"; IconFilename: "{app}\sdrbox.ico"; Comment: "Gives plugged-in radios the USB driver they need"
Name: "{group}\SDR box command prompt"; Filename: "{app}\sdr-shell.cmd"; WorkingDir: "{localappdata}\sdrbox"; IconFilename: "{app}\sdrbox.ico"; Comment: "sdrbox, sdrdsp and the radio tools"
Name: "{group}\Stations, logs and recordings"; Filename: "{localappdata}\sdrbox"
Name: "{group}\SDR box on Windows (web page)"; Filename: "{#Page}/blob/main/docs/windows.md"
Name: "{userdesktop}\SDR box dashboard"; Filename: "{app}\sdrbox-dashboard.cmd"; WorkingDir: "{app}"; IconFilename: "{app}\sdrbox.ico"; Tasks: desktop
Name: "{userstartup}\SDR box dashboard"; Filename: "{app}\sdrbox-dashboard.cmd"; Parameters: "--no-open"; WorkingDir: "{app}"; IconFilename: "{app}\sdrbox.ico"; Flags: runminimized; Tasks: signin

[Run]
; What the first start of the portable zip does: paths of the bundled Python.
Filename: "{cmd}"; Parameters: "/d /s /c """"{app}\_env.cmd"""""; StatusMsg: "Preparing the bundled Python..."; Flags: runhidden
Filename: "{app}\radio-drivers.cmd"; Description: "Set up the radio drivers (plug the radios in first)"; Flags: postinstall skipifsilent; Check: not Updating
Filename: "{app}\sdrbox-dashboard.cmd"; Description: "Start the dashboard"; Flags: postinstall skipifsilent nowait

[UninstallDelete]
; What Python and the decoders wrote next to their files.
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\bin\decoders"

[Code]
var
  Replaces, Looked, Asked: Boolean;

function Personal: String;
begin
  Result := ExpandConstant('{localappdata}\sdrbox');
end;

{ The switch of `sdrbox online off` (online.py). }
function OfflineMark: String;
begin
  Result := Personal + '\var\lib\sdrbox\online\offline';
end;

{ Whether an earlier version is in the chosen folder; asked before and after its
  files are replaced, so the first answer counts. }
function Updating: Boolean;
begin
  if not Looked then begin
    Replaces := FileExists(ExpandConstant('{app}\installed.txt'));
    Looked := True;
  end;
  Result := Replaces;
end;

{ An update empties three folders and the uninstaller deletes them, so they must
  be ours: a folder with anything else in it is refused. }
function Occupied(const Dir: String): Boolean;
var
  Found: TFindRec;
begin
  Result := False;
  if FileExists(AddBackslash(Dir) + 'installed.txt') then
    Exit;
  if FindFirst(AddBackslash(Dir) + '*', Found) then
    try
      repeat
        if (Found.Name <> '.') and (Found.Name <> '..') then
          Result := True;
      until Result or not FindNext(Found);
    finally
      FindClose(Found);
    end;
end;

function OccupiedText(const Dir: String): String;
begin
  Result := Dir + ' has other files in it. Choose a new or an empty folder.';
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if (CurPageID = wpSelectDir) and Occupied(WizardDirValue) then begin
    SuppressibleMsgBox(OccupiedText(WizardDirValue), mbError, MB_OK, IDOK);
    Result := False;
  end;
end;

{ The box is ticked as the dashboard has it now, not as it was at the last update.
  Without windows the pages change too: what /TASKS= asks for stays then. }
procedure CurPageChanged(CurPageID: Integer);
begin
  if (CurPageID = wpSelectTasks) and not Asked and not WizardSilent then begin
    Asked := True;
    if FileExists(OfflineMark) then
      WizardSelectTasks('offline')
    else
      WizardSelectTasks('!offline');
  end;
end;

{ An update without its windows leaves the switch as it is. }
procedure KeepOnlineChoice;
begin
  if WizardSilent and Updating then
    Exit;
  if WizardIsTaskSelected('offline') then begin
    ForceDirectories(ExtractFileDir(OfflineMark));
    SaveStringToFile(OfflineMark, 'on' + #13#10, False);
  end else if not WizardSilent then
    DeleteFile(OfflineMark);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if Occupied(ExpandConstant('{app}')) then
    Result := OccupiedText(ExpandConstant('{app}'));
end;

{ A stations file that is still the untouched example goes with the version that
  brought it: the first start puts the new example there. }
procedure DropOldExample;
var
  Mine, Example: AnsiString;
  Etc: String;
begin
  Etc := Personal + '\etc\sdrbox\';
  if FileExists(Etc + '.configured') then
    Exit;
  if LoadStringFromFile(Etc + 'stations.yaml', Mine) and
     LoadStringFromFile(ExpandConstant('{app}\app\examples\stations.yaml'), Example) and
     (Mine = Example) then
    DeleteFile(Etc + 'stations.yaml');
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssInstall) and Updating then
    DropOldExample;
  if CurStep = ssPostInstall then
    KeepOnlineChoice;
end;

{ The programs that run from this folder, as "python.exe, rtl_433.exe". }
function Running: String;
var
  Locator, Service, List, Process: Variant;
  Path, Dir, Name: String;
  I: Integer;
begin
  Result := '';
  Dir := Lowercase(AddBackslash(ExpandConstant('{app}')));
  try
    Locator := CreateOleObject('WbemScripting.SWbemLocator');
    Service := Locator.ConnectServer('.', 'root\CIMV2');
    List := Service.ExecQuery('SELECT ExecutablePath FROM Win32_Process WHERE ExecutablePath IS NOT NULL');
    for I := 0 to List.Count - 1 do begin
      Process := List.ItemIndex(I);
      Path := Process.ExecutablePath;
      Name := ExtractFileName(Path);
      if (Pos(Dir, Lowercase(Path)) = 1) and (Pos('unins', Lowercase(Name)) <> 1) and (Pos(Name, Result) = 0) then begin
        if Result <> '' then
          Result := Result + ', ';
        Result := Result + Name;
      end;
    end;
  except
    Log('cannot list the running programs: ' + GetExceptionMessage);
  end;
end;

function InitializeUninstall: Boolean;
var
  Names: String;
begin
  Result := True;
  repeat
    Names := Running;
    if Names = '' then
      Exit;
    Log('still running: ' + Names);
    Result := not UninstallSilent;
    if Result then
      Result := MsgBox('SDR box is still running (' + Names + ').' + #13#10#13#10 +
        'Close its window, then choose Retry.', mbError, MB_RETRYCANCEL) = IDRETRY;
  until not Result;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if (CurUninstallStep = usPostUninstall) and not UninstallSilent and DirExists(Personal) then
    if MsgBox('Delete your stations, settings, logs and recordings too?' + #13#10#13#10 +
      'They are in ' + Personal + '. This cannot be undone.', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      if not DelTree(Personal, True, True, True) then
        MsgBox('Some files in ' + Personal + ' could not be deleted.', mbError, MB_OK);
end;
