@echo off
setlocal
cd /d "%~dp0"
echo Downloading the local coding model (about 9 GB).
python -X utf8 -m nexus.launcher start
if errorlevel 1 goto end
set "OLLAMA_HOST=127.0.0.1:11435"
set "OLLAMA_NO_CLOUD=1"
"%LOCALAPPDATA%\Programs\Ollama\ollama.exe" pull qwen2.5-coder:14b
:end
pause
