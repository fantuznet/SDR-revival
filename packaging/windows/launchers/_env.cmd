@echo off
@rem Shared setup for the sdrbox launchers: called with "call", never run alone.
@rem The program is in python\, app\ and bin\ next to this file. Settings, logs
@rem and recordings: SDRBOX_ROOT if you set it; else %LOCALAPPDATA%\sdrbox when
@rem the setup program put this here (it leaves installed.txt), data\ otherwise.
set "SDRBOX_HOME=%~dp0"
if not defined SDRBOX_ROOT if exist "%SDRBOX_HOME%installed.txt" set "SDRBOX_ROOT=%LOCALAPPDATA%\sdrbox"
if not defined SDRBOX_ROOT set "SDRBOX_ROOT=%SDRBOX_HOME%data"
set "SDRBOX_PY=%SDRBOX_HOME%python"
set "PATH=%SDRBOX_PY%;%SDRBOX_PY%\Library\mingw-w64\bin;%SDRBOX_PY%\Library\usr\bin;%SDRBOX_PY%\Library\bin;%SDRBOX_PY%\Scripts;%SDRBOX_HOME%bin;%PATH%"
for /d %%D in ("%SDRBOX_HOME%bin\decoders\*") do call set "PATH=%%~fD;%%PATH%%"
set "SOAPY_SDR_ROOT=%SDRBOX_PY%\Library"
@rem GNU Radio Companion stops when GNU Radio's own path has an accented letter,
@rem as a user name can have. The short name Windows keeps for the folder has none.
for %%D in ("%SDRBOX_PY%\Library") do set "GR_PREFIX=%%~sD"
set "SDRBOX_SDRDSP_DIR=%SDRBOX_HOME%app"
set "SDRBOX_SCRIPTS_DIR=%SDRBOX_HOME%app\scripts"
set "SDRBOX_SDRDSP_PYTHON=%SDRBOX_PY%\python.exe"
set "SDRBOX_PRISTINE=%SDRBOX_HOME%app\examples\stations.yaml"
set "PYTHONPATH=%SDRBOX_HOME%app"
set "PYTHONUTF8=1"
set "PYTHONNOUSERSITE=1"
@rem numpy sets 0.9 GB aside in every program otherwise, more with more cores (#429).
if not defined OPENBLAS_NUM_THREADS set "OPENBLAS_NUM_THREADS=1"
if not exist "%SDRBOX_PY%\.unpacked" (
  echo First start: fixing paths of the bundled Python, this takes a minute...
  "%SDRBOX_PY%\Scripts\conda-unpack.exe" || exit /b 1
  type nul > "%SDRBOX_PY%\.unpacked"
)
if not exist "%SDRBOX_ROOT%\etc\sdrbox\stations.yaml" (
  mkdir "%SDRBOX_ROOT%\etc\sdrbox" 2>nul
  copy /y "%SDRBOX_PRISTINE%" "%SDRBOX_ROOT%\etc\sdrbox\stations.yaml" >nul
)
exit /b 0
