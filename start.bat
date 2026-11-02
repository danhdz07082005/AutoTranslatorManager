@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"
echo Starting Auto Translator Manager...

set "HASH_FILE=.requirements.hash"
for /f "usebackq delims=" %%H in (`powershell -NoProfile -ExecutionPolicy Bypass -Command "(Get-FileHash 'requirements.txt' -Algorithm MD5).Hash"`) do set "CURR_HASH=%%H"

set "STORED_HASH="
if exist "%HASH_FILE%" set /p STORED_HASH=<"%HASH_FILE%"

if not "%CURR_HASH%"=="%STORED_HASH%" (
    echo Checking and installing required libraries...
    pip install -r requirements.txt
    if errorlevel 1 (
        echo [ERROR] Failed to install required libraries.
        pause
        exit /b 1
    )
    echo %CURR_HASH%>"%HASH_FILE%"
)

python run_app.py
