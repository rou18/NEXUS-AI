# NEXUS AI 설치 및 실행 안내 (INSTALLATION)

> 상태: 실험적 알파 / 개발 동결 (2026-12-17). 이 문서는 로컬 시험 환경 구성만 설명합니다. 운영 서버 배포는 검증되지 않았습니다.

## 1. 최소 요구 사항

- Python **3.12 이상**
- Git
- 브라우저(업무 보드 접속용)

Python 런타임은 표준 라이브러리만 사용합니다. 별도 Python 패키지 설치가 필수는 아닙니다. 회귀 시험에는 `pytest`가 필요할 수 있습니다.

선택 구성요소:

| 구성요소 | 용도 | 없을 때 |
|---|---|---|
| Ollama + 로컬 모델 | 로컬 AI 계획·콘텐츠·코드·검수 | 모의·비모델 기능만 사용 가능 |
| Node.js 20+ | 프런트엔드 시험 | Python 기능은 사용 가능 |
| Docker Desktop(Linux 컨테이너) | 생성 코드·브라우저 격리 QA | 해당 검사 제한 |
| FFmpeg/FFprobe | 영상 생성·검증 | 영상 기능 제한 |
| Chromium/Playwright | 브라우저 QA | 브라우저 자동 검사 제한 |

## 2. 받기

```bash
git clone <your-fork-or-repository-url>
cd <repository-folder>
```

원본 저장소에 직접 쓰기 권한이 없으면 먼저 Fork합니다. 실제 비밀값이 든 설정 파일을 복사하거나 커밋하지 마세요.

## 3. 환경 확인

```bash
python --version
python -X utf8 -m nexus env-report
python -X utf8 -m nexus --help
```

`env-report`는 Python 버전, SQLite, UTF-8, 상태·작업 폴더 접근성을 JSON으로 보여줍니다.

## 4. 업무 보드 실행

저장소 루트에서:

```bash
python -X utf8 -m nexus.task_board --port 8770
```

브라우저에서 <http://127.0.0.1:8770/>을 엽니다. 서버는 기본적으로 로컬호스트에만 바인딩됩니다.

- 자동으로 브라우저 열기(Windows 등): `python -X utf8 -m nexus.task_board --port 8770 --open`
- 상태 확인: `python -X utf8 -m nexus.task_board --status`
- 종료: 실행 중인 터미널에서 `Ctrl+C`
- 업무 실행 엔진 없이 보드만 열기: `--no-run` (제한 기능)

기본 저장 위치는 `.nexus/task-board/board.db`와 `.nexus/state.db`이며 `.gitignore`로 제외됩니다.

## 5. Windows 실행 파일

| 파일 | 용도 |
|---|---|
| `Run-Pixel-Office.cmd` | 로컬 업무 보드·가상 사옥 시작 |
| `Run-Team-Office.cmd` | Windows 팀 사무실 조회 창 |
| `Run-NEXUS.cmd` | 로컬 AI 한국어 대화 실행 |
| `Start-NEXUS-API.cmd` | 로컬 제어 API 시작(기본 127.0.0.1:8765) |
| `Start-Local-AI.cmd` | 로컬 모델 서버 시작 보조 |
| `Setup-Coder.cmd` | 코딩 모델 다운로드 보조(약 9GB, 로컬 Ollama 필요) |
| `Setup-Development.cmd` | 고정 Node·Chromium Docker 이미지 준비 보조 |
| `Stop-NEXUS.cmd` | 긴급 중단 |
| `Resume-Enabled.cmd` | 중단 해제(작업 재개는 별도) |
| `Save-NVIDIA-Key.cmd` | NVIDIA 키를 Windows Credential Manager에 저장 |
| `List-Skills.cmd` | 등록된 지침 카드 목록 |

`Setup-Coder.cmd`와 `Setup-Development.cmd`는 로컬 도구와 이미지를 내려받습니다. 동결 기간에는 꼭 필요한 경우에만 실행하세요.

## 6. 로컬 모델(Ollama) 설정

Ollama를 별도로 설치한 뒤 로컬 모델을 준비합니다. 예시 설정은 다음 모델 이름을 사용합니다.

```bash
ollama pull qwen3:8b
ollama pull qwen2.5-coder:14b
```

선택적으로 콘텐츠 경로용 모델을 설정할 수 있습니다. 실제 설치 여부는 `ollama list`로 확인하세요. 예시 설정의 엔드포인트는 `127.0.0.1:11435`(MASTER/CPU)와 `127.0.0.1:11436`(WORKER/GPU)입니다. 환경에 맞게 `config/desktop.example.json`을 복사해 조정하세요.

기본 실행은 로컬 모델만 사용하며 유료 클라우드로 자동 전환하지 않습니다. NVIDIA 경로는 선택 사항이며 별도 허용·예산·확인 절차가 필요합니다.

## 7. 설정 파일

안전한 예제 파일을 복사해 로컬 파일을 만듭니다. 아래 로컬 파일들은 `.gitignore`로 제외됩니다.

| 예제 | 로컬 파일 예 | 설명 |
|---|---|---|
| `config/desktop.example.json` | `config/local.json` | 모드, 로컬 모델, 노드, 동시성, 타임아웃 |
| `config/nvidia.example.json` | `config/nvidia.local.json` | 선택 NVIDIA 경로의 한도·모델 설정 |
| `config/blog-editor.example.json` | `config/blog-editor.local.json` | 로컬 블로그 편집기 연결 |
| `config/discord.example.json` | `config/discord.json` | Discord 서버·채널·관리자 ID(예시는 가짜 ID) |
| `config/discord-profiles.example.json` | `config/discord-profiles.local.json` | 웹훅·아바타 캐시(빈 예시) |
| `config/browser.example.json` | `config/browser.local.json` | 로컬 Chromium 컨테이너 이미지 ID |
| `config/environments/*.example.json` | 환경별 로컬 설정 | MASTER/WORKER/데스크톱 예시 |
| `.env.example` | 환경 변수 | 선택적 NVIDIA 키 입력 예시(빈 값) |

예:

```bash
cp config/desktop.example.json config/local.json
python -X utf8 -m nexus --config config/local.json run "hello.txt에 안녕하세요라고 쓰고 점검해"
```

## 8. Discord 연동(선택)

Discord 연동은 실제 서버 권한과 봇 토큰이 필요합니다. 준비 없이 실행하지 마세요.

- 봇 토큰은 환경 변수 `NEXUS_DISCORD_TOKEN`으로만 설정합니다.
- 서버 ID는 `config/discord.json`(무시됨) 또는 `NEXUS_DISCORD_GUILD`로 설정합니다.
- 관리자 사용자 ID는 `NEXUS_DISCORD_MANAGER_IDS` 또는 설정의 `manager_ids`로 설정합니다.
- 상태 확인: `python -X utf8 -m nexus discord-status --config config/discord.json` (설정이 있는 경우).
- `discord-setup --apply`는 실제 Discord 서버 이름·카테고리·채널에 변경을 가할 수 있으므로 본인이 소유한 시험 서버에서만 사용하세요.
- 기본 상태에서는 자동 외부 게시가 비활성입니다. 네트워크 전송을 허용하려면 명시적 환경 변수와 설정이 필요합니다.
- 실제 웹훅 URL·토큰·길드/사용자 ID를 저장소에 올리지 마세요. 노출 시 즉시 폐기·재발급하세요.

## 9. Docker 격리 검사(선택)

Docker Desktop(Linux 컨테이너)이 준비된 Windows 환경에서는 `Setup-Development.cmd`가 고정 Node·Chromium 이미지를 준비합니다. 이미지 ID는 `config/browser.local.json`에 기록됩니다. Docker가 없으면 컨테이너 검사는 건너뛰거나 차단됩니다.

## 10. 시험 실행

```bash
python -m pytest tests -q
node --test nexus/task_board_assets/*.test.mjs examples/office/*.test.mjs
```

- `tests/test_sprint*.py` 일부는 내부 개발 증거 fixture를 사용하므로 공개 정리본에서 제외되었습니다. 재배포 권한이 확인되지 않은 캐릭터 이미지에 의존하는 `tests/test_sprint35r.py`도 제외되었고, `nexus/task_board_assets/sprites.test.mjs`는 카탈로그 메타데이터와 CSS 배치만 검사합니다. 해당 시험의 전체 결과는 내부 개발 스냅샷 기록을 참조하세요.
- 공개 알파에는 캐릭터 스프라이트 PNG와 `art-source/highres/`가 포함되지 않습니다. UI 코드는 로드되지만 캐릭터 스프라이트 이미지는 표시되지 않습니다.
- Docker/Chromium 검사는 환경 변수와 로컬 이미지가 있어야 실행됩니다.
- 모든 시험이 통과해도 운영 준비 완료를 뜻하지 않습니다. [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md)와 [KNOWN_ISSUES.md](KNOWN_ISSUES.md)를 확인하세요.

## 11. 종료와 데이터 보존

- 보드·API·봇은 실행 터미널에서 `Ctrl+C`로 종료합니다.
- `.nexus/`, `.nexus-temp/`, `sandbox/`는 삭제하지 말고 먼저 백업하세요.
- 백업 도구 예: `python -X utf8 -m nexus backup-create --environment test`, `backup-verify`, `backup-restore --dry-run`.
- 운영 데이터의 자동 삭제는 지원하지 않습니다.

## 12. 운영 배포 관련 주의

Ubuntu 실제 배포, 24시간 무인 운영, 외부 게시, 실제 투자 거래는 검증되지 않았거나 정책상 비활성입니다. 이 저장소를 운영 서비스로 배포하지 마세요.
