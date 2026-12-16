@echo off
rem A command prompt with every bundled tool on PATH: sdrbox, sdrdsp,
rem SoapySDRUtil, rtl_test, hackrf_info, airspy_info, bladeRF-cli, decoders.
call "%~dp0_env.cmd" || exit /b 1
doskey sdrbox="%SDRBOX_PY%\python.exe" -m sdrbox $*
doskey sdrdsp="%SDRBOX_PY%\python.exe" -m sdrdsp $*
echo sdrbox for Windows. Try: SoapySDRUtil --find   or   sdrbox --simulate demo status
cmd /k
