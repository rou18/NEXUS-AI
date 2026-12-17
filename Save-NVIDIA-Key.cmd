@echo off
cd /d "%~dp0"
echo NEXUS AI - Save NVIDIA key to Windows Credential Manager
echo Paste the key at the hidden prompt. Do not paste it in chat.
python -m nexus credential-set
echo.
echo If stored is shown above, the credential was saved.
pause
