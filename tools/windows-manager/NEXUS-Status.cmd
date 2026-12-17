@echo off
setlocal
cd /d "%~dp0"
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0NEXUS-Manager.ps1" -Action Status %*
set "NEXUS_RESULT=%errorlevel%"
if "%~1"=="" pause
exit /b %NEXUS_RESULT%
