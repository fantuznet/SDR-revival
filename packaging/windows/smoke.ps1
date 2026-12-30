<#
.SYNOPSIS
  Unzips the Windows bundle into a folder with spaces and an accented letter
  and checks it works from there:
  launchers, GNU Radio, SoapySDR modules, driver tools, a shell pipeline,
  decoders, the dashboard in demo mode, and the sdrdsp test suite.
#>
param([Parameter(Mandatory)][string]$Zip, [string]$Dest = (Join-Path $env:LOCALAPPDATA 'Temp\sdrbox smoke für Funk'))
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$failures = [System.Collections.Generic.List[string]]::new()

function Check($what, [scriptblock]$test) {
  try {
    $out = & $test 2>&1 | Out-String
    if ($LASTEXITCODE) { throw "exit code $LASTEXITCODE`n$out" }
    Write-Output "ok   $what"
    if ($out.Trim()) { $out.Trim() -split "`n" | Select-Object -First 30 | ForEach-Object { "       $_" } }
  } catch {
    Write-Output "FAIL $what`n$_"
    $failures.Add($what)
  }
  $global:LASTEXITCODE = 0
}

Remove-Item -Recurse -Force $Dest -ErrorAction SilentlyContinue
& 7z x -bso0 -bsp0 "-o$Dest" $Zip
$Home_ = (Get-ChildItem $Dest -Directory | Select-Object -First 1).FullName
Write-Output "unpacked to $Home_"
# In the bundle's environment, as the launchers set it up.
function InEnv([string]$line) { cmd /d /c "call `"$Home_\_env.cmd`" && $line" }

Check 'first start (conda-unpack) and sdrbox --version' { cmd /d /c "`"$Home_\sdrbox.cmd`" --version" }
# By content. What Python itself writes at a start is by time, and does not count here.
Check 'the Python code came compiled' {
  InEnv "python -I `"$PSScriptRoot\compile_python.py`" --check `"$Home_\app\sdrdsp`" `"$Home_\python\Lib\site-packages\sdrbox`" `"$Home_\python\Lib`""
}
Check 'sdrdsp --help' { cmd /d /c "`"$Home_\sdrdsp.cmd`" --help" }
Check 'GNU Radio imports' { InEnv 'python -c "from gnuradio import gr, blocks, analog, filter, soapy; print(gr.version())"' }
Check 'SoapySDR loads RTL-SDR, Airspy, Airspy HF+, HackRF and bladeRF modules' {
  $info = InEnv 'SoapySDRUtil --info' | Out-String
  Write-Output $info
  foreach ($m in 'rtlsdr', 'airspy', 'airspyhf', 'hackrf', 'bladerf') {
    if ($info -notmatch "(?i)$m") { throw "SoapySDR module $m missing" }
  }
}
Check 'SoapySDR Python bindings' { InEnv 'python -c "import SoapySDR; print(SoapySDR.getAPIVersion())"' }
Write-Output 'radio tools in python\Library\bin:'
Get-ChildItem "$Home_\python\Library\bin\*.exe" | Where-Object { $_.Name -match '(?i)rtl|hackrf|airspy|blade|soapy' } |
  ForEach-Object { "    $($_.Name)" }
Check 'driver tools on PATH' {
  foreach ($t in 'rtl_test', 'rtl_fm', 'hackrf_info', 'airspy_info', 'airspyhf_info', 'bladeRF-cli', 'SoapySDRUtil', 'sox') {
    $p = InEnv "where $t" | Select-Object -First 1
    if (-not $p) { throw "$t not found" }
    Write-Output "$t -> $p"
  }
}
Check 'POSIX pipeline (sh, env, dd)' {
  $o = InEnv 'sh -c "printf abcdef | env X=1 dd bs=4096 iflag=fullblock 2>/dev/null"' | Out-String
  if ($o.Trim() -ne 'abcdef') { throw "got '$o'" }
}
$pins = Get-Content -Raw "$PSScriptRoot\decoders.json" | ConvertFrom-Json
Check 'the licence of every part is in the bundle' {
  $list = Get-Content -Raw "$Home_\THIRD-PARTY.txt"
  foreach ($d in $pins.decoders) {
    if (-not (Test-Path "$Home_\bin\decoders\$($d.name)\LICENSE.txt")) { throw "$($d.name) has no licence text" }
    if ($list -notmatch [regex]::Escape("$($d.name) $($d.version)")) { throw "$($d.name) is not in THIRD-PARTY.txt" }
    foreach ($p in $d.parts) {
      if ($list -notmatch [regex]::Escape("with $($p.name)")) { throw "$($p.name) of $($d.name) is not in THIRD-PARTY.txt" }
    }
  }
  Write-Output "$(@(Get-ChildItem "$Home_\licences" -Directory).Count) packages with their licence texts"
}
foreach ($d in $pins.decoders) {
  Check "decoder $($d.name) is on PATH" { InEnv "where $($d.exe)" }
}
Check 'direwolf starts on audio from a pipe (first lines shown)' {
  # As commands.direwolf_cmd starts it. Without a sound card it stops after its settings.
  $app = "$($Home_ -replace '\\','/')/app"
  $out = InEnv "sh -c `"head -c 96000 /dev/zero | (cd '$app/scripts' && exec env PYTHONPATH='$app' python -m sdrdsp.winpipe --lines direwolf -c direwolf-rx.conf -r 48000 -t 0 -) 2>&1 | head -n 25`"" | Out-String
  Write-Output $out
  if ($out -notmatch 'Reading config file' -or $out -match 'Could not open configuration|Ready to accept') { throw 'it did not take its settings' }
}
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole('Administrators')
if ($admin) {
  # Makes a device entry that looks like an RTL-SDR, and removes it again.
  Check 'sdrbox drivers gives a made-up RTL-SDR the WinUSB driver' { InEnv "python `"$Repo\packaging\windows\check_drivers.py`"" }
} else {
  Write-Output 'skip the driver step: it needs an administrator'
}
Check 'sdrbox extras check (the win column of components.txt)' { cmd /d /c "`"$Home_\sdrbox.cmd`" extras" ; cmd /d /c "`"$Home_\sdrbox.cmd`" extras check" }
Check 'sdrbox status with simulated radios' { cmd /d /c "`"$Home_\sdrbox.cmd`" --simulate demo status" }
Check 'sdrbox doctor writes its report' {
  $report = cmd /d /c "`"$Home_\sdrbox.cmd`" doctor --stdout" | Out-String
  if ($report -notmatch 'Radios and their drivers' -or $report -notmatch 'Stations file check') { throw $report }
  if ($report -notmatch '(?m)^sdrbox \S+ \(commit [0-9a-f]{8}\)') { throw "the report does not say the commit: $($report.Substring(0, 300))" }
}
Check 'sdrbox stores its files under data\' {
  if (-not (Test-Path "$Home_\data\etc\sdrbox\stations.yaml")) { throw 'no data\etc\sdrbox\stations.yaml' }
}
Check 'dashboard answers in demo mode' {
  $p = Start-Process -PassThru -WindowStyle Hidden cmd -ArgumentList '/d', '/c', "`"$Home_\sdrbox.cmd`" --simulate demo serve --host 127.0.0.1 --port 8099"
  try {
    $ok = $false
    foreach ($i in 1..60) {
      Start-Sleep -Seconds 1
      try { $r = Invoke-RestMethod http://127.0.0.1:8099/api/status; $ok = $true; break } catch { }
    }
    if (-not $ok) { throw 'no answer on :8099 after 60 s' }
    Write-Output ("devices: " + (@($r.devices).Count) + ", jobs: " + (@($r.jobs).Count))
    $html = Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8099/
    if ($html.StatusCode -ne 200) { throw "dashboard page: $($html.StatusCode)" }
    # The live spectrum closes with its page: sdrdsp once kept running, and kept the radio.
    $radio = (Invoke-RestMethod http://127.0.0.1:8099/api/spectrum/sources).devices | Where-Object ok | Select-Object -First 1
    $view = curl.exe -s --max-time 60 "http://127.0.0.1:8099/api/spectrum/stream?source=device:$($radio.name)&once=true" | Out-String
    if ($view -notmatch 'event: row') { throw "no live spectrum of '$($radio.name)': $view" }
    foreach ($i in 1..20) {
      $left = @(Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" | Where-Object CommandLine -match '-m sdrdsp spectrum')
      if (-not $left) { break }
      Start-Sleep -Seconds 1
    }
    if ($left) { throw "the live spectrum still runs 20 s after its page closed: $($left.CommandLine)" }
    Write-Output "live spectrum of $($radio.name): rows came, and it ended $i s after its page"
  } finally {
    taskkill /T /F /PID $p.Id 2>&1 | Out-Null
    # taskkill exits non-zero (e.g. 255) when part of the tree is already
    # gone; that is cleanup, not the check's result.
    $global:LASTEXITCODE = 0
  }
}
# The switch for clear DMR and TETRA calls, typed in cmd and in PowerShell. In both somebody
# who types only `calls switch on` must see the whole command, and nothing may be written.
$switch = "$Home_\data\etc\sdrdsp\clear-traffic.toml"
Remove-Item -Force $switch -ErrorAction SilentlyContinue
$who = 'HB9XYZ, radio officer'; $why = 'network of our own club'
$shells = [ordered]@{
  cmd = { param($more) cmd /d /c "echo yes| `"$Home_\sdrdsp.cmd`" calls switch $more 2>&1" }
  PowerShell = {
    param($more)
    # Its own quoting: Windows PowerShell passes it on in another way than cmd.
    powershell -NoProfile -Command "'yes' | & '$Home_\sdrdsp.cmd' calls switch $($more -replace '"', "'") 2>&1 | ForEach-Object { [string]`$_ }; exit `$LASTEXITCODE"
  }
}
foreach ($shell in $shells.Keys) {
  Check "calls switch on in $shell, without its options" {
    $out = & $shells[$shell] 'on' | Out-String
    $code = $LASTEXITCODE; $global:LASTEXITCODE = 0
    Write-Output $out
    if ($code -ne 2) { throw "exit code $code" }
    if ($out -notmatch 'sdrdsp calls switch on --who' -or $out -match 'sudo') { throw 'it does not show the command for Windows' }
    if (Test-Path $switch) { throw 'it wrote the switch' }
  }
  Check "calls switch on and off in $shell" {
    $out = & $shells[$shell] "on --who `"$who`" --reason `"$why`" --freq 451.2125M --yes" | Out-String
    Write-Output $out
    if ($LASTEXITCODE) { throw "exit code $LASTEXITCODE" }
    if (-not (Test-Path $switch)) { throw "no $switch" }
    if (($out -replace '\s') -notmatch 'data\\+etc\\+sdrdsp\\+clear-traffic\.toml') { throw 'it does not say which file it wrote' }
    if ($out -notmatch 'sdrdsp calls codecs dmr') { throw 'it does not say how to build a voice decoder' }
    $toml = Get-Content -Raw -Encoding UTF8 $switch
    if ($toml -notmatch [regex]::Escape($who) -or $toml -notmatch [regex]::Escape($why)) { throw $toml }
    $out = & $shells[$shell] 'off' | Out-String
    if ($LASTEXITCODE -or (Test-Path $switch)) { throw "still on: $out" }
  }
}
Check 'the dashboard reads the switch, and takes test mode without a login' {
  $p = Start-Process -PassThru -WindowStyle Hidden cmd -ArgumentList '/d', '/c', "`"$Home_\sdrbox.cmd`" serve --host 127.0.0.1 --port 8098 --no-autostart"
  try {
    $calls = $null
    foreach ($i in 1..60) {
      Start-Sleep -Seconds 1
      try { $calls = Invoke-RestMethod http://127.0.0.1:8098/api/calls; break } catch { }
    }
    if (-not $calls) { throw 'no answer on :8098 after 60 s' }
    if ($calls.demo -or $calls.allowed.permanent) { throw ($calls | ConvertTo-Json -Depth 5) }
    if (-not $calls.private -or $calls.voice_command -ne 'sdrdsp calls codecs') { throw 'private or voice_command is wrong' }
    if ($calls.terminal.open -notmatch 'sdr-shell\.cmd') { throw $calls.terminal.open }
    $env:SDRBOX_URL = 'http://127.0.0.1:8098'
    $out = & $shells['cmd'] "on --who `"$who`" --reason `"$why`" --yes" | Out-String
    Write-Output $out
    if ($LASTEXITCODE -or $out -notmatch 'reads it\.') { throw 'it does not say that this dashboard reads the switch' }
    $calls = Invoke-RestMethod http://127.0.0.1:8098/api/calls
    if ($calls.allowed.permanent.who -ne $who) { throw 'the dashboard does not see the switch' }
    & $shells['cmd'] 'off' | Out-Null
    $ask = @{ who = $who; reason = $why; hours = 1; channels = '451.2125M' } | ConvertTo-Json
    $null = Invoke-RestMethod http://127.0.0.1:8098/api/calls/test -Method Post -Body $ask -ContentType application/json -Headers @{ 'X-Sdrbox' = '1' }
    $calls = Invoke-RestMethod http://127.0.0.1:8098/api/calls
    if ($calls.allowed.test.who -ne $who -or $calls.allowed.permanent) { throw 'test mode did not start' }
  } finally {
    Remove-Item Env:\SDRBOX_URL -ErrorAction SilentlyContinue
    taskkill /T /F /PID $p.Id 2>&1 | Out-Null
    $global:LASTEXITCODE = 0
  }
}
Check 'sdrdsp simulated receive through GNU Radio' {
  cmd /d /c "`"$Home_\sdrdsp.cmd`" testsignal --help"
}

# The repository's sdrdsp and sdrbox tests with the bundled Python (test tools added here only).
# --durations shows the slowest tests, so a timing flake (#121) leaves real numbers.
Check 'install pytest into the unpacked copy (not shipped)' { InEnv 'python -m pip install --quiet pytest pytest-xdist hypothesis httpx' }
Check 'sdrdsp test suite with the bundled Python' {
  Push-Location $Repo
  try { $out = InEnv "python -m pytest -q -n auto -p no:cacheprovider -rfs --tb=short --durations=5 tests" } finally { Pop-Location }
  # Passed: only the last lines, what was skipped and why, and the count.
  if ($LASTEXITCODE) { $out } else { $out | Select-Object -Last 30 }
}
# The voice decoders for recorded calls, built here as their owner would (docs/clear-traffic.md),
# must give the same samples as those that Linux builds. They are deleted at the end.
$codecs = "$Home_\data\usr\local\lib\sdr-box-codecs"
Check 'calls codecs asks before it builds' {
  $out = cmd /d /c "echo.| `"$Home_\sdrdsp.cmd`" calls codecs dmr 2>&1" | Out-String
  $code = $LASTEXITCODE; $global:LASTEXITCODE = 0
  if ($code -ne 2 -or $out -notmatch '8359197' -or (Test-Path $codecs)) { throw "exit code ${code}: $out" }
}
foreach ($system in 'dmr', 'tetra') {
  Check "calls codecs $system" {
    $out = cmd /d /c "`"$Home_\sdrdsp.cmd`" calls codecs $system --yes 2>&1" | Out-String
    $code = $LASTEXITCODE; $global:LASTEXITCODE = 0
    Write-Output $out
    if ($system -eq 'tetra' -and $out -match 'could not get https://www\.etsi\.org') {
      Write-Output "::warning::ETSI's server gave no file: its speech decoder was not tested in this run"
      return
    }
    if ($code -or $out -notmatch '"same_as_on_linux": true') { throw "exit code $code" }
  }
}
Check 'recorded calls with the real voice decoder' {
  $env:SDRDSP_TEST_VOICE_CODECS = $codecs
  Push-Location $Repo
  try { $out = InEnv "python -m pytest -q -p no:cacheprovider -rs tests/test_calls.py tests/test_calls_codecs.py -k `"decoder or wav or silence`"" | Out-String }
  finally { Pop-Location; Remove-Item Env:\SDRDSP_TEST_VOICE_CODECS }
  Write-Output $out
}
Check 'calls codecs remove' {
  $out = cmd /d /c "`"$Home_\sdrdsp.cmd`" calls codecs remove 2>&1" | Out-String
  if ($LASTEXITCODE -or (Test-Path $codecs)) { throw $out }
}
Check 'an aircraft station decodes a recording' {
  Push-Location $Repo
  try { $out = InEnv "python -m pytest -q -p no:cacheprovider -rs tests/test_adsb.py -k windows_station" | Out-String } finally { Pop-Location }
  Write-Output $out
  if ($out -notmatch '\b1 passed') { throw "not run: $out" }
}

if ($failures.Count) {
  Write-Output "`n$($failures.Count) check(s) failed:"; $failures | ForEach-Object { "  - $_" }
  exit 1
}
Write-Output "`nall smoke checks passed"
