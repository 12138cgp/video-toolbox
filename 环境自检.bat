@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
if exist "%~dp0视频工具箱.exe" (
    start "" "%~dp0视频工具箱.exe" --check
    exit /b 0
)
if not exist "%~dp0scripts\self-check.ps1" goto missing
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\self-check.ps1"
if errorlevel 1 goto failed
exit /b 0
:missing
echo Video Toolbox source or executable was not found next to this launcher.
:failed
pause
exit /b 1
