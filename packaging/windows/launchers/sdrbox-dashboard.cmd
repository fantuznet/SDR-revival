@echo off
rem Double-click: starts the jobs and the dashboard on http://127.0.0.1:8080
rem (this computer only). Add  --host 0.0.0.0  to reach it from the network,
rem or  --simulate demo  to try it without radios.
setlocal
call "%~dp0_env.cmd" || exit /b 1
start "" http://127.0.0.1:8080/
"%SDRBOX_PY%\python.exe" -m sdrbox serve --host 127.0.0.1 %*
pause
