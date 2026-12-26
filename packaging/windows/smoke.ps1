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
Check 'sdrdsp --help' { cmd /d /c "`"$Home_\sdrdsp.cmd`" --help" }
Check 'GNU Radio imports' { InEnv 'python -c "from gnuradio import gr, blocks, analog, filter, soapy; print(gr.version())"' }
Check 'SoapySDR loads RTL-SDR, Airspy, HackRF and bladeRF modules' {
  $info = InEnv 'SoapySDRUtil --info' | Out-String
  Write-Output $info
  foreach ($m in 'rtlsdr', 'airspy', 'hackrf', 'bladerf') {
    if ($info -notmatch "(?i)$m") { throw "SoapySDR module $m missing" }
  }
}
Check 'SoapySDR Python bindings' { InEnv 'python -c "import SoapySDR; print(SoapySDR.getAPIVersion())"' }
Write-Output 'radio tools in python\Library\bin:'
Get-ChildItem "$Home_\python\Library\bin\*.exe" | Where-Object { $_.Name -match '(?i)rtl|hackrf|airspy|blade|soapy' } |
  ForEach-Object { "    $($_.Name)" }
Check 'driver tools on PATH' {
  foreach ($t in 'rtl_test', 'rtl_fm', 'hackrf_info', 'airspy_info', 'bladeRF-cli', 'SoapySDRUtil', 'sox') {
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
