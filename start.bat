@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Task Manager Plus - 127.0.0.1
echo.
echo   Task Manager Plus  /  Total Network Speed + Speed Test
echo   Close this window (or press Ctrl+C) to stop the local service.
echo.
python server.py
pause
