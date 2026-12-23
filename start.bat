@echo off
setlocal
cd /d "%~dp0"

set "PY_CMD="
where python >nul 2>nul
if %errorlevel%==0 set "PY_CMD=python"

if not defined PY_CMD (
    where py >nul 2>nul
    if %errorlevel%==0 set "PY_CMD=py -3"
)

if not defined PY_CMD (
    if exist ".venv\Scripts\python.exe" set "PY_CMD=.venv\Scripts\python.exe"
)

if not defined PY_CMD (
    echo [VeriPR] Python 3.12+ was not found on PATH or in .venv.
    echo Install Python from https://www.python.org/downloads/ and run start.bat again.
    pause
    exit /b 1
)

%PY_CMD% start.py %*
set "EXIT_CODE=%errorlevel%"
if not "%EXIT_CODE%"=="0" (
    echo.
    echo [VeriPR] Exited with code %EXIT_CODE%.
    pause
)
exit /b %EXIT_CODE%
