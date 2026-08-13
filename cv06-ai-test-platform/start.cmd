@echo off
setlocal
cd /d "%~dp0"
set "BUNDLED_PYTHON=C:\Users\linnea.lin\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
if exist "%BUNDLED_PYTHON%" (
  "%BUNDLED_PYTHON%" server.py
) else (
  py -3 server.py
)
endlocal

