@echo off
cd /d "%~dp0"
python -m nexus.launcher start
if errorlevel 1 pause
