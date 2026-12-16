@echo off
setlocal
call "%~dp0_env.cmd" || exit /b 1
"%SDRBOX_PY%\python.exe" -m sdrdsp %*
exit /b %ERRORLEVEL%
