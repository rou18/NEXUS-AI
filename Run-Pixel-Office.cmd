@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo NEXUS 픽셀 사무실 - 로컬 업무 보드
echo 이미 실행 중이면 중복 실행하지 않고 기존 화면을 엽니다.
echo 상태 확인: python -X utf8 -m nexus.task_board --port 8770 --status
python -X utf8 -m nexus.task_board --port 8770 --open
if errorlevel 1 pause
