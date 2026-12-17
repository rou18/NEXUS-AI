@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo NEXUS AI - 로컬 AI 한국어 대화
echo 필요한 경우 로컬 AI 서비스를 자동으로 시작합니다.
echo 작업 중 Ctrl+C로 긴급 중단합니다. 대화 종료는 종료를 입력하세요.
python -X utf8 -m nexus.launcher run
pause
