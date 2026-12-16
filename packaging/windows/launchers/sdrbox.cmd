@echo off
setlocal
call "%~dp0_env.cmd" || exit /b 1
"%SDRBOX_PY%\python.exe" -m sdrbox %*
exit /b %ERRORLEVEL%
