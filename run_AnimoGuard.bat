@echo off
title AnimoGuard Server Launcher
echo =========================================
echo       Starting AnimoGuard Server...
echo =========================================
echo.

:: Get the directory of this script
set SCRIPT_DIR=%~dp0
cd /d "%SCRIPT_DIR%"

echo Current Directory: %CD%

:: Automatically open the browser to the dashboard
start http://localhost:5002

:: Run the application using the local virtual environment
venv\Scripts\python.exe src2/app.py

echo.
echo Server has stopped or crashed. See any errors above.
pause
