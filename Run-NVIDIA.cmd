@echo off
cd /d "%~dp0"
echo NVIDIA optional mode. Sends task data to NVIDIA; free-policy gates apply.
python -m nexus.launcher nvidia
pause
