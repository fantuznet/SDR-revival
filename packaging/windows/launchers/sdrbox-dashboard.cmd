@echo off
rem Double-click: starts the jobs and the dashboard on http://127.0.0.1:8080
rem (this computer only) and shows it in the browser. Close this window to stop.
rem Add  --simulate demo  to try it without radios,  --no-open  to leave the
rem browser alone, or  --host 0.0.0.0  to reach it from the network (docs\windows.md).
title SDR box dashboard: close this window to stop it
setlocal
call "%~dp0_env.cmd" || goto failed
"%SDRBOX_PY%\python.exe" -m sdrbox serve --open --allow-edit --host 127.0.0.1 %*
if not errorlevel 1 exit /b 0
:failed
pause
exit /b 1
