@echo off
setlocal
set "BROWSER=%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"
if not exist "%BROWSER%" set "BROWSER=%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"
if not exist "%BROWSER%" (
    echo Bitte REW-Sichtcheck.html in Microsoft Edge oder Google Chrome oeffnen.
    pause
    exit /b 1
)
start "" "%BROWSER%" "%~dp0REW-Sichtcheck.html"
