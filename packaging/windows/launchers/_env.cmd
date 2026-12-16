@echo off
@rem Shared setup for the sdrbox launchers: called with "call", never run alone.
@rem Everything stays inside this folder: the program in python\ and app\,
@rem settings, logs and recordings in data\ (or SDRBOX_ROOT if you set it).
set "SDRBOX_HOME=%~dp0"
if not defined SDRBOX_ROOT set "SDRBOX_ROOT=%SDRBOX_HOME%data"
set "SDRBOX_PY=%SDRBOX_HOME%python"
set "PATH=%SDRBOX_PY%;%SDRBOX_PY%\Library\mingw-w64\bin;%SDRBOX_PY%\Library\usr\bin;%SDRBOX_PY%\Library\bin;%SDRBOX_PY%\Scripts;%SDRBOX_HOME%bin;%PATH%"
for /d %%D in ("%SDRBOX_HOME%bin\decoders\*") do call set "PATH=%%~fD;%%PATH%%"
set "SOAPY_SDR_ROOT=%SDRBOX_PY%\Library"
set "SDRBOX_SDRDSP_DIR=%SDRBOX_HOME%app"
set "SDRBOX_SCRIPTS_DIR=%SDRBOX_HOME%app\scripts"
set "SDRBOX_SDRDSP_PYTHON=%SDRBOX_PY%\python.exe"
set "PYTHONPATH=%SDRBOX_HOME%app"
set "PYTHONUTF8=1"
set "PYTHONNOUSERSITE=1"
if not exist "%SDRBOX_PY%\.unpacked" (
  echo First start: fixing paths of the bundled Python, this takes a minute...
  "%SDRBOX_PY%\Scripts\conda-unpack.exe" || exit /b 1
  type nul > "%SDRBOX_PY%\.unpacked"
)
if not exist "%SDRBOX_ROOT%\etc\sdrbox\stations.yaml" (
  mkdir "%SDRBOX_ROOT%\etc\sdrbox" 2>nul
  copy /y "%SDRBOX_HOME%app\examples\stations.yaml" "%SDRBOX_ROOT%\etc\sdrbox\stations.yaml" >nul
)
exit /b 0
