@echo off
cd /d "%~dp0"
".venv\Scripts\python.exe" -m jobclaw.launcher
if errorlevel 1 pause
