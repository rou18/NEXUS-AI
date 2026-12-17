@echo off
cd /d "%~dp0"
echo Optional Codex advice. Sends your question to OpenAI and uses included plan allowance.
echo No API key, purchase, automatic fallback or file execution. Maximum 2 requests per UTC day.
python -m nexus.launcher codex
pause
