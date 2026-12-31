<#
.SYNOPSIS
  Installs, updates and removes SDR box with the setup program, as a person
  would but without its windows, and checks what is left behind each time.

.DESCRIPTION
  For the CI runner (.github/workflows/windows.yml): it uses the account's real
  %LOCALAPPDATA%\sdrbox and Start menu, so it refuses to run where SDR box is
  in use. The program goes into a folder with spaces and an accented letter.
#>
param([Parameter(Mandatory)][string]$Setup)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$Setup = (Resolve-Path $Setup).Path
$Temp = $env:RUNNER_TEMP ?? $env:TEMP
$App = Join-Path $Temp 'Programme für Funk\SDR box'
$Data = Join-Path $env:LOCALAPPDATA 'sdrbox'
$Menu = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\SDR box'
$Entry = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{0AA13F0F-DEA2-403C-AFA8-7C88C9A06091}_is1'
$Url = 'http://127.0.0.1:8099'
if ((Test-Path $Data) -or (Test-Path $Entry)) { throw "SDR box is in use on this computer ($Data)" }

function Expect($ok, $what) {
  if (-not $ok) { throw "FAIL $what" }
  Write-Output "ok   $what"
}
function Ours { @(Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -like "$App\*" }) }
function Install([string[]]$More) {
  $log = Join-Path $Temp "setup-$(Get-Random).log"
  $watch = [Diagnostics.Stopwatch]::StartNew()
  $p = Start-Process -PassThru -Wait $Setup -ArgumentList (@('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', "/LOG=`"$log`"") + $More)
  Write-Output "     setup: exit code $($p.ExitCode) after $([int]$watch.Elapsed.TotalSeconds) s"
  if ($p.ExitCode) { Get-Content $log -Tail 60 }
  $script:SetupExit = $p.ExitCode
}
function Uninstall {
  $script:UninstallLog = Join-Path $Temp "uninstall-$(Get-Random).log"
  $watch = [Diagnostics.Stopwatch]::StartNew()
  $p = Start-Process -PassThru -Wait "$App\unins000.exe" -ArgumentList '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', "/LOG=`"$UninstallLog`""
  Write-Output "     uninstaller: exit code $($p.ExitCode) after $([int]$watch.Elapsed.TotalSeconds) s"
  $script:UninstallExit = $p.ExitCode
}
# Keep a failed uninstall readable even if the entire Python tree remains.
function Show-Left {
  $limit = 40
  Write-Output "     left in the program folder (first $limit entries)"
  Get-ChildItem -LiteralPath $App -Force -Recurse -Depth 8 -ErrorAction SilentlyContinue |
    Select-Object -First $limit | ForEach-Object { "       $($_.FullName.Substring($App.Length))  $($_.Attributes)" }
  Ours | Select-Object -First 10 | ForEach-Object { "       running: $($_.ProcessId) $($_.Name)" }
  if ($UninstallLog) {
    $tail = @(Get-Content -LiteralPath $UninstallLog -Tail 256 -ErrorAction SilentlyContinue)
    $tail -match 'fail|error|in use|denied|not empty|exit code' | Select-Object -Last $limit | ForEach-Object { "       log: $_" }
    $tail | Select-Object -Last 15 | ForEach-Object { "       end of the log: $_" }
  }
}
function Start-Dashboard {
  $script:Dashboard = Start-Process -PassThru -WindowStyle Minimized "$App\sdrbox-dashboard.cmd" -ArgumentList '--simulate', 'demo', '--no-open', '--port', '8099'
  foreach ($i in 1..90) {
    Start-Sleep -Seconds 1
    try { return Invoke-RestMethod "$Url/api/status" } catch { }
  }
  throw "no dashboard on $Url after 90 s"
}
function Wait-Gone($what) {
  foreach ($i in 1..60) { if (-not (& $what)) { return $true }; Start-Sleep -Seconds 1 }
  return -not (& $what)  # Check once more after the last second of waiting.
}

Write-Output '==> a folder with something else in it is refused'
New-Item -ItemType Directory -Force "$App\python" | Out-Null
Set-Content "$App\python\mine.txt" 'not from SDR box'
$UninstallLog = $null
Expect ((Show-Left) -match 'mine\.txt') 'the report shows a leftover file even without an uninstall log'
Install "/DIR=`"$App`""
Expect ($SetupExit -ne 0 -and (Test-Path "$App\python\mine.txt") -and -not (Test-Path "$App\app")) 'nothing is installed over other files'
Remove-Item -Recurse $App

Write-Output '==> install'
Install "/DIR=`"$App`"", '/TASKS=desktop,signin,offline'
Expect ($SetupExit -eq 0) 'the setup program ends well'
Expect (Test-Path "$App\python\.unpacked") "the bundled Python's paths are fixed"
$links = Get-ChildItem $Menu | ForEach-Object BaseName
Write-Output "     Start menu: $($links -join ', ')"
Expect ('SDR box dashboard' -in $links -and 'Radio drivers' -in $links) 'the Start menu has the dashboard and the radio drivers'
Expect (Test-Path (Join-Path ([Environment]::GetFolderPath('Startup')) 'SDR box dashboard.lnk')) 'it starts at sign-in when asked to'
$version = (& "$App\sdrbox.cmd" --version) -replace '^sdrbox '
Expect ((Get-ItemProperty $Entry).DisplayVersion -eq $version) "Windows lists version $version, the one that runs"
Write-Output "     switch: $(Test-Path "$Data\var\lib\sdrbox\online\offline")"
Expect ((& "$App\sdrbox.cmd" online | Out-String) -match 'Nothing goes online by itself') 'nothing goes online by itself when asked for'
& "$App\sdrbox.cmd" online on
Expect ((Test-Path "$Data\etc\sdrbox\stations.yaml") -and -not (Test-Path "$App\data")) 'personal files are outside the program folder'

Write-Output '==> update while the dashboard runs'
Set-Content "$App\python\old.txt" 'from the version before'
Add-Content "$Data\etc\sdrbox\stations.yaml" '# my own line'
New-Item -ItemType Directory -Force "$Data\srv\sdr\iq" | Out-Null
Set-Content "$Data\srv\sdr\iq\mine.cs8" 'a recording'
$status = Start-Dashboard
Expect (@($status.jobs).Count -gt 0) "the dashboard runs with $(@($status.jobs).Count) jobs"
Expect $status.editable 'its stations can be edited'
$stray = Get-PSDrive -PSProvider FileSystem | ForEach-Object { "$($_.Name):\var\lib\sdrbox" } | Where-Object { Test-Path $_ }
Expect (-not $stray -and (Test-Path "$Data\var\lib\sdrbox\backups")) "its files are in $Data and nowhere else $stray"
Uninstall
Expect ((Test-Path "$App\sdrbox.cmd") -and (Ours)) 'the uninstaller refuses while SDR box runs'
Install @()
Expect ($SetupExit -eq 0) 'the update ends well'
Expect (-not (Ours)) 'the dashboard and its decoders were closed first'
Expect (-not (Test-Path "$App\python\old.txt")) 'nothing of the old version is left'
Expect (Test-Path "$App\python\.unpacked") 'it went into the same folder'
Expect (-not (Test-Path "$Data\var\lib\sdrbox\online\offline")) 'the online switch stays as the person left it'
Expect ((Get-Content -Raw "$Data\etc\sdrbox\stations.yaml") -match 'my own line' -and (Test-Path "$Data\srv\sdr\iq\mine.cs8")) 'stations and recordings are untouched'
$null = Start-Dashboard
Write-Output 'ok   the dashboard starts again'
taskkill /T /F /PID $Dashboard.Id 2>&1 | Out-Null
Expect (Wait-Gone { Ours }) 'and stops'

Write-Output '==> the untouched example is replaced with a new one'
Copy-Item "$App\app\examples\stations.yaml" "$Data\etc\sdrbox\stations.yaml"
Add-Content "$App\app\examples\stations.yaml" '# an older example'
Add-Content "$Data\etc\sdrbox\stations.yaml" '# an older example'
Install @()
Expect ($SetupExit -eq 0 -and (Get-FileHash "$Data\etc\sdrbox\stations.yaml").Hash -eq (Get-FileHash "$App\app\examples\stations.yaml").Hash) 'the first start still finds an untouched example'

Write-Output '==> uninstall'
Uninstall
$gone = ($UninstallExit -eq 0) -and (Wait-Gone { Test-Path -LiteralPath $App })
if (-not $gone) { Show-Left }
Expect ($UninstallExit -eq 0) 'the uninstaller ends well'
Expect $gone 'the program folder is gone'
Expect (-not (Test-Path $Entry) -and -not (Test-Path $Menu)) 'and so are the Start menu entries and the entry in Windows'
Expect (Test-Path "$Data\srv\sdr\iq\mine.cs8") 'the recordings are still there'
Remove-Item -Recurse -Force $Data
Write-Output "`nthe setup program works"
exit 0
