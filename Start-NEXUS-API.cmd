@echo off
cd /d "%~dp0"
python -m nexus.launcher start
if errorlevel 1 goto failed
python -m nexus.api --config config/desktop.example.json --port 8765
:failed
pause
