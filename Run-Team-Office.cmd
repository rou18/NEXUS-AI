@echo off
chcp 65001 >nul
cd /d "%~dp0"
python -X utf8 -m nexus.team_office
if errorlevel 1 pause
