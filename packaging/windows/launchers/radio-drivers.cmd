@echo off
rem Double-click with the radios plugged in: gives those that need it the USB
rem driver Windows brings along (WinUSB). Windows asks for permission once.
title SDR box: radio drivers
setlocal
call "%~dp0_env.cmd" && "%SDRBOX_PY%\python.exe" -m sdrbox drivers install
echo.
pause
