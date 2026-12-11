@echo off
rem Double-click to install as a skill pack. For plugin mode run: install.ps1 -Plugin
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
echo.
pause
