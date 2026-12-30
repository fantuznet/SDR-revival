<#
.SYNOPSIS
  Builds the Windows downloads of sdrbox and sdrdsp: a portable zip and a
  setup program with the same content.

.DESCRIPTION
  1. Creates a conda environment from environment.yml (Python, GNU Radio,
     SoapySDR and the RTL-SDR, Airspy, Airspy HF+, HackRF and bladeRF drivers, conda-forge).
  2. pip-installs sdrbox into it and packs it relocatable with conda-pack
     (the launchers run conda-unpack on first start), without the files that
     exclude.txt names.
  3. Copies sdrdsp, the flowgraphs and examples to app\ and the decoders
     pinned in decoders.json to bin\decoders\. The POSIX shell and tools
     for decoder pipelines (sh, env, dd) come with the environment (MSYS2
     builds from conda-forge, in python\Library\usr\bin).
     Licence texts and THIRD-PARTY.txt, the list of all parts: licences.py.
  4. Zips it as dist\sdrbox-windows-x64-<version>.zip and compiles setup.iss
     into dist\sdrbox-windows-x64-<version>-setup.exe (Inno Setup 6), each
     with a .sha256 file.

  Every download is pinned by sha256. Runs on the GitHub windows runner
  (.github/workflows/windows.yml) and on any Windows PC with conda or
  Miniforge.
#>
param(
  [string]$Out = 'dist',
  [string]$Work = '',
  [string]$Iscc = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
  [string]$Conda = $(if ($env:CONDA) { Join-Path $env:CONDA 'Scripts\conda.exe' } else { 'conda' })
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
if (-not $Work) { $Work = Join-Path ($env:RUNNER_TEMP ?? $env:TEMP) 'sdrbox-win' }

$Here = $PSScriptRoot
$Repo = (Resolve-Path (Join-Path $Here '..\..')).Path
$Version = (Select-String -Path "$Repo\sdrbox\pyproject.toml" -Pattern '^version = "(.+)"').Matches[0].Groups[1].Value
$Name = "sdrbox-windows-x64-$Version"
$Env = Join-Path $Work 'env'
$Stage = Join-Path $Work $Name

function Step($text) { Write-Output "==> $text" }
function Get-Pinned($url, $sha256, $dest) {
  Invoke-WebRequest -Uri $url -OutFile $dest -UseBasicParsing
  $got = (Get-FileHash -Algorithm SHA256 $dest).Hash.ToLowerInvariant()
  if ($got -ne $sha256.ToLowerInvariant()) {
    throw "sha256 mismatch for $url`n  expected $sha256`n  got      $got"
  }
}

if (-not (Test-Path $Iscc)) { throw "Inno Setup 6 not found at $Iscc (-Iscc, https://jrsoftware.org/isdl.php)" }
Remove-Item -Recurse -Force $Work -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force $Work, $Stage, $Out | Out-Null

Step "conda environment (GNU Radio, SoapySDR, drivers)"
& $Conda env create --yes --quiet -p $Env -f "$Here\environment.yml"
if ($LASTEXITCODE) { throw "conda env create failed" }
& $Conda list -p $Env --export | Out-File -Encoding utf8 (Join-Path $Work 'conda-packages.txt')
& $Conda list -p $Env --explicit | Out-File -Encoding utf8 (Join-Path $Work 'conda-explicit.txt')
if ($LASTEXITCODE) { throw "could not record the explicit conda environment" }
$Foreign = Get-Content (Join-Path $Work 'conda-explicit.txt') | Where-Object {
  $_ -match '^https://' -and $_ -notmatch '^https://conda\.anaconda\.org/conda-forge/'
}
if ($Foreign) { throw "packages outside conda-forge:`n$($Foreign -join "`n")" }

Step "sdrbox $Version into the environment"
& "$Env\python.exe" -c "import importlib.metadata as m; assert m.version('setuptools') == '84.2.1'; assert m.version('wheel') == '0.48.0'"
if ($LASTEXITCODE) { throw "unexpected sdrbox build backend versions" }
& "$Env\python.exe" -m pip install --quiet --no-deps --no-compile --no-build-isolation "$Repo\sdrbox"
if ($LASTEXITCODE) { throw "pip install sdrbox failed" }

Step "pack the environment (relocatable)"
$Skip = Get-Content "$Here\exclude.txt" | Where-Object { $_ -and $_ -notmatch '^#' }
& "$Env\Scripts\conda-pack.exe" -p $Env --format no-archive -o "$Stage\python" --quiet @($Skip | ForEach-Object { '--exclude', $_ })
if ($LASTEXITCODE) { throw "conda-pack failed" }
foreach ($dll in 'mkl_*.dll', 'libclang-*.dll') {
  if (Get-ChildItem "$Stage\python\Library\bin" -Filter $dll) { throw "$dll is in the bundle again (environment.yml, exclude.txt)" }
}
Copy-Item (Join-Path $Work 'conda-packages.txt') "$Stage\python\conda-packages.txt"
Copy-Item (Join-Path $Work 'conda-explicit.txt') "$Stage\python\conda-explicit.txt"

Step "sdrdsp, flowgraphs, examples"
$App = Join-Path $Stage 'app'
New-Item -ItemType Directory -Force $App | Out-Null
robocopy "$Repo\sdrdsp" "$App\sdrdsp" /E /XD __pycache__ /XF *.pyc /NFL /NDL /NJH /NJS | Out-Null
# Not app\gnuradio: a folder of that name on PYTHONPATH would hide the real GNU Radio package.
robocopy "$Repo\gnuradio\flowgraphs" "$App\flowgraphs" /E /NFL /NDL /NJH /NJS | Out-Null
robocopy "$Repo\config" "$App\config" /E /NFL /NDL /NJH /NJS | Out-Null
New-Item -ItemType Directory -Force "$App\examples", "$App\scripts" | Out-Null
# What stations read (SDRBOX_SCRIPTS_DIR): Dire Wolf's receive-only config. Recorder
# stations run sdrdsp here, so record-iq.sh is not needed.
# Dire Wolf for Windows has no "null" output device: name the first sound
# card (it only receives; nothing is ever played or keyed).
(Get-Content -Raw "$Repo\scripts\direwolf-rx.conf") -replace '(?m)^ADEVICE stdin null', 'ADEVICE stdin 0' |
  Set-Content -NoNewline -Encoding ascii "$App\scripts\direwolf-rx.conf"
Copy-Item "$Repo\sdrbox\examples\*" "$App\examples\"
Copy-Item "$Repo\LICENSE" "$Stage\LICENSE.txt"
Copy-Item "$Here\README-Windows.txt" "$Stage\README-Windows.txt"
Copy-Item "$Here\launchers\*.cmd" "$Stage\"
Step "compile the Python code, sdrbox and sdrdsp too"
& "$Env\python.exe" -I "$Here\compile_python.py" "$App\sdrdsp" "$Stage\python\Lib\site-packages\sdrbox" "$Stage\python\Lib"
if ($LASTEXITCODE) { throw "the Python code in the bundle is not compiled" }
# Which source this is, for `sdrbox doctor`. For a pull request CI names its own commit,
# since what is checked out there is a merge that nobody can look up later.
$Commit = if ($env:SDRBOX_COMMIT) { $env:SDRBOX_COMMIT } else { git -C $Repo rev-parse HEAD }
if ($Commit -match '^[0-9a-f]{40}$') { "commit $Commit" | Out-File -Encoding ascii "$Stage\build.txt" }
else { Write-Warning 'not a git checkout: the build does not say its commit' }

$Pins = Get-Content -Raw "$Here\decoders.json" | ConvertFrom-Json

$Bin = Join-Path $Stage 'bin'
New-Item -ItemType Directory -Force $Bin | Out-Null

Step "decoders with official Windows builds"
$Dec = Join-Path $Bin 'decoders'
New-Item -ItemType Directory -Force $Dec | Out-Null
foreach ($d in $Pins.decoders) {
  Write-Output "    $($d.name) $($d.version)"
  $file = Join-Path $Work ([IO.Path]::GetFileName($d.url))
  Get-Pinned $d.url $d.sha256 $file
  $dest = Join-Path $Dec $d.name
  if ($file.EndsWith('.zip')) {
    Expand-Archive -Path $file -DestinationPath $dest -Force
    # Flatten a single top-level folder so the .exe sits in bin\decoders\<name>.
    $kids = @(Get-ChildItem $dest)
    if ($kids.Count -eq 1 -and $kids[0].PSIsContainer) {
      Get-ChildItem $kids[0].FullName | Move-Item -Destination $dest
      Remove-Item $kids[0].FullName
    }
  } else {
    New-Item -ItemType Directory -Force $dest | Out-Null
    Copy-Item $file $dest
  }
  if ($d.exe -and -not (Test-Path (Join-Path $dest $d.exe))) {
    $found = Get-ChildItem -Recurse -Filter $d.exe $dest | Select-Object -First 1
    if (-not $found) { throw "$($d.name): $($d.exe) not found in the download" }
    Get-ChildItem $found.DirectoryName | Move-Item -Destination $dest -Force
  }
  foreach ($part in $d.drop) { Remove-Item -Recurse -Force (Join-Path $dest $part) }
  Get-Pinned $d.licence_url $d.licence_sha256 (Join-Path $dest 'LICENSE.txt')
}

Step "licence texts"
& "$Env\python.exe" -I "$Here\licences.py" $Stage $Env "$Here\decoders.json"
if ($LASTEXITCODE) { throw "a licence text is missing" }

function Write-Hash($file) {
  $hash = (Get-FileHash -Algorithm SHA256 $file).Hash.ToLowerInvariant()
  "$hash  $([IO.Path]::GetFileName($file))" | Out-File -Encoding ascii -NoNewline "$file.sha256"
  Write-Output "built $file ($([math]::Round((Get-Item $file).Length / 1MB)) MB)"
}
$files = Get-ChildItem -Recurse -File $Stage
$size = [math]::Round(($files | Measure-Object Length -Sum).Sum / 1MB)
$longest = ($files | ForEach-Object { $_.FullName.Length - $Stage.Length - 1 } | Measure-Object -Maximum).Maximum
Write-Output "staged $Stage ($($files.Count) files, $size MB, longest path $longest characters)"

Step "zip"
$Zip = Join-Path (Resolve-Path $Out) "$Name.zip"
Remove-Item -Force $Zip -ErrorAction SilentlyContinue
Push-Location $Work
& 7z a -tzip -mx=5 -bso0 -bsp0 $Zip $Name
if ($LASTEXITCODE) { throw "7z failed" }
Pop-Location
Write-Hash $Zip

Step "setup program"
& $Iscc /Qp "/DVersion=$Version" "/DStage=$Stage" "/O$(Resolve-Path $Out)" "$Here\setup.iss"
if ($LASTEXITCODE) { throw "Inno Setup failed" }
Write-Hash (Join-Path (Resolve-Path $Out) "$Name-setup.exe")
