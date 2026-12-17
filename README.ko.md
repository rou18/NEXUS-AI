# NEXUS AI

> **PROJECT STATUS: DEVELOPMENT FROZEN**  
> **RELEASE STATUS: PUBLIC ALPHA**  
> **MAINTENANCE STATUS: COMMUNITY DRIVEN**  
> **OWNER DEVELOPMENT: SUSPENDED**  
> **EXTRA COST: 0 KRW**  
> **실험적 알파 단계. 정식 운영 승인 없음.**

NEXUS AI는 로컬 우선 방식의 실험적 멀티 에이전트 작업 공간입니다. 웹 업무 보드, 2D 픽셀 가상 사옥, 37명 논리 조직, Ollama 기반 로컬 AI 실행, 격리 QA·검증 도구, Discord 연동 계층, 백업·복구 도구를 포함합니다.

2026-12-17(KST)에 모든 신규 기능 개발을 무기한 중단했습니다. 보안 검증을 통과한 공개 알파는 <https://github.com/rou18/NEXUS-AI>에 MIT License로 공개되어 있습니다. 완성된 제품이나 운영 가능한 서비스로 간주하지 마세요.

## 현재 상태

- **전체 RC-01:** FAILED
- **제한적 RC-01:** PARTIAL
- **사용자 인수 시험 후보:** READY (사전 검증 스냅샷)
- **정식 운영 승인:** NOT GRANTED
- **활성 전문팀:** 0
- **공개 알파 회귀 검증(2026-12-17, 공개 트리 추출본):** Python 1285 passed, 0 failed, 11 skipped, 176 subtests / Node 73 passed, 0 failed. 자산 제외 전 내부 개발 스냅샷은 Python 1458개가 통과했습니다. 이 결과는 로컬 스냅샷 증거이며 모든 환경을 보장하지 않습니다.
- **미실행:** 24시간 무인 운영, Ubuntu 실제 배포, 실제 외부 게시·업로드, 실제 투자 거래, 모델 실패·타임아웃 실시간 주입, 유료 클라우드 실행.

자세한 내용은 [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md), [KNOWN_ISSUES.md](KNOWN_ISSUES.md)를 확인하세요.

## 주요 기능

- **업무 보드:** SQLite 기반 로컬 웹 보드. 업무 상태·우선순위·팀별 보기, 실행 이력, 결과 다운로드, 재작업·취소 API, 무결성 검사를 제공합니다.
- **픽셀 사옥:** 7개 층, 37명 논리 프로필(총괄 1 + 팀장 6 + 팀원 30), 6개 전문팀으로 구성된 가상 사옥입니다. 재배포 권한이 확인되지 않은 캐릭터 스프라이트 이미지는 공개 알파에서 제외되어 있으며 비공개 저장소에 보존되어 있습니다.
- **로컬 AI 실행:** Ollama를 이용한 계획·콘텐츠·코드·검수 경로입니다. 기본 실행은 유료 클라우드로 자동 전환하지 않습니다.
- **전문팀 워크플로:** T1 영상, T2 애플리케이션 개발, T3 블로그, T4 QA, T5 연구개발, T6 모의 투자 분석을 제공합니다.
- **안전·복구:** 승인 게이트, 멱등성 키, SQLite 영속성, 임대·펜싱 복구, 백업·검증·복구 도구, 결과 해시, 격리 실행 검사를 제공합니다.
- **연동:** Discord 설정·구성, 봇, 웹훅 카드, 네트워크 오용 방지 가드를 포함합니다. 외부 게시는 명시적 허용과 설정 없이는 비활성입니다.
- **Windows·Ubuntu 도구:** Windows `.cmd` 실행 파일과 Python 서비스·배포·환경 점검 도구를 포함합니다.

## 전문팀별 상태

| 팀 | 분야 | 상태 | 설명 |
|---|---|---|---|
| T1 | 영상 | 조건부 사용 가능 | 기술적 MP4·자막 검사는 통과할 수 있으나 콘텐츠 품질 개선과 사람 검토가 필요합니다. 자동 업로드는 없습니다. |
| T2 | 애플리케이션 개발 | 운영 비활성화 | 검증 반복 실패(52/64), 구조 수리 미완료, 감사 결함이 남아 있습니다. 런타임 게이트가 운영 실행을 차단합니다. |
| T3 | 블로그 | 시험 전용 | 긴 제목 원고의 길이·중복 제목 결함으로 차단됩니다. 격리 시험만 허용합니다. |
| T4 | QA | 제한 운영 후보 | 독립 검수·결함 반려·재작업·취소 흐름은 로컬에서 검증했습니다. 사람 승인이 필요합니다. |
| T5 | 연구개발 | 시험 전용 | 분류·재검수 상한은 검증했으나 개선 과제의 운영 소스 반영은 소유자 승인이 필요합니다. |
| T6 | 투자 | 제한 운영 후보 | 독립 재계산이 포함된 모의 투자 분석만 제공합니다. 실사용 결함이 남고 실제 주문은 지원하지 않습니다. |

**정식 운영 승인된 전문팀은 없습니다.**

## 요구 사항

- Python 3.12+
- Git
- 선택: Node.js 20+ (프런트엔드 시험, 격리 브라우저 검사)
- 선택: Ollama와 로컬 모델 `qwen3:8b`, `qwen2.5-coder:14b` 등
- 선택: Docker Desktop(Linux 컨테이너) — 생성 코드·컨테이너 QA용
- 선택: FFmpeg/FFprobe — 영상 검사용
- 선택: Chromium/Playwright — 브라우저 QA용

Python 런타임은 표준 라이브러리만 사용합니다. `pytest`는 시험 실행 시 선택적으로 필요합니다.

## 빠른 시작

저장소 루트에서:

```bash
python -X utf8 -m nexus env-report
python -X utf8 -m nexus.task_board --port 8770
```

브라우저에서 <http://127.0.0.1:8770/>을 여세요. 보드는 로컬호스트에만 바인딩됩니다. 종료는 터미널에서 `Ctrl+C`, 상태 확인은 다음 명령을 사용합니다.

```bash
python -X utf8 -m nexus.task_board --status
```

다른 진입점:

```bash
python -X utf8 -m nexus --help
python -X utf8 -m nexus doctor
python -X utf8 -m nexus.api --config config/desktop.example.json --port 8765
```

Windows에서는 `Run-Pixel-Office.cmd`, `Run-Team-Office.cmd`, `Run-NEXUS.cmd`, `Start-NEXUS-API.cmd`, `Stop-NEXUS.cmd`, `Setup-Coder.cmd`, `Setup-Development.cmd`를 사용할 수 있습니다. 서비스 시작이나 모델 다운로드 전에 [INSTALLATION.md](INSTALLATION.md)를 읽으세요.

## 설정과 비밀정보

안전한 예제 파일을 제공합니다.

- `config/desktop.example.json`
- `config/nvidia.example.json`
- `config/blog-editor.example.json`
- `config/discord.example.json`
- `config/discord-profiles.example.json`
- `config/browser.example.json`
- `config/environments/desktop.example.json`
- `config/environments/master.example.json`
- `.env.example`

예제를 `config/local.json`, `config/discord.json`처럼 무시되는 로컬 파일로 복사한 뒤 본인 값을 입력하세요. 실제 토큰, 웹훅 URL, 사용자 ID, 개인 키, 데이터베이스 파일, 개인 경로를 커밋하지 마세요.

- Discord 봇 토큰: `NEXUS_DISCORD_TOKEN` 환경 변수 또는 로컬 자격 증명 저장소를 사용합니다.
- Discord 서버·관리자: 무시되는 `config/discord.json` 및/또는 `NEXUS_DISCORD_GUILD`, `NEXUS_DISCORD_MANAGER_IDS`를 사용합니다.
- NVIDIA 키: `Save-NVIDIA-Key.cmd` 또는 `python -m nexus credential-set`으로 Windows 자격 증명 관리자에 저장합니다. NVIDIA 경로는 선택 사항입니다.
- 상태, 데이터베이스, 작업 폴더, 로그, 로컬 설정은 `.gitignore`로 제외됩니다.

## 시험

```bash
python -m pytest tests -q
node --test nexus/task_board_assets/*.test.mjs examples/office/*.test.mjs
```

일부 시험은 Docker, Chromium, 로컬 Ollama 또는 내부 개발 이력에 보존된 증거 fixture가 필요합니다. 공개용 정리본에서는 내부 증거에 의존하는 일부 시험을 제외했을 수 있습니다. [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md)를 확인하세요.

## 알려진 결함과 한계

실험적 알파입니다. Discord 상호작용 지연, Discord 실행 절차 미완성, SSH 터널 복구 문제, 업무 분류 오류, 중복 업무 위험, 담당·단계 기록 누락, AAPL 인식 실패, 주식 분석의 담당 오배정, 영상·블로그 품질 부족, T2 개발 검증 실패, 장시간 무인 운영 미검증 등의 결함이 있습니다. 자세한 내용은 [KNOWN_ISSUES.md](KNOWN_ISSUES.md)를 확인하세요.

공개 알파에서는 생성 픽셀 캐릭터 스프라이트, 고해상도 캐릭터 제작 원본, 라이선스가 불명확한 외부 스킬 기반 지침 카드 2종도 제외했습니다. 자세한 내용은 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)를 확인하세요.

## 기여

외부 기여자는 저장소를 Fork한 뒤 Pull Request를 보내세요. 원본 저장소의 직접 수정 권한을 요청하지 마세요. [CONTRIBUTING.md](CONTRIBUTING.md), [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md), `.github/` 템플릿을 확인하세요.

PR 전 확인:

- 인증정보, 개인정보, 비공개 로그, 로컬 데이터베이스를 포함하지 않습니다.
- 재배포 권한이 불분명한 에셋·외부 콘텐츠를 추가하지 않습니다.
- [CONTRIBUTING.md](CONTRIBUTING.md)의 디자인 잠금 정책을 따릅니다.
- 보안 문제는 [SECURITY.md](SECURITY.md)에 따라 비공개로 신고합니다.

## 보안

GitHub 비공개 취약점 신고/보안 권고 기능으로 신고하세요. 비밀값이나 악용 세부 내용을 공개 이슈에 올리지 마세요. [SECURITY.md](SECURITY.md)를 확인하세요.

## 문서

- [README.md](README.md) — 영문 README
- [ARCHITECTURE.md](ARCHITECTURE.md) — 시스템 구조
- [INSTALLATION.md](INSTALLATION.md) — 설치와 실행
- [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md) — SPRINT 57까지의 실제 상태
- [KNOWN_ISSUES.md](KNOWN_ISSUES.md) — 확인된 결함과 추정 원인
- [CHANGELOG.md](CHANGELOG.md) — 개발 요약
- [ROADMAP.md](ROADMAP.md) — 동결 정책과 커뮤니티 방향
- [PROJECT_FREEZE.md](PROJECT_FREEZE.md) — 동결 조건과 보존 범위
- [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) — 라이선스, 출처 고지, 제외 자산 안내

## 라이선스

NEXUS AI는 **MIT License**로 공개됩니다. Copyright (c) 2026 rou18. 전체 라이선스 본문은 [LICENSE](LICENSE), 제3자 출처와 제외 자산은 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)를 확인하세요.

공개 저장소: <https://github.com/rou18/NEXUS-AI>
