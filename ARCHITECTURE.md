# NEXUS AI 아키텍처

> 상태: 실험적 알파 / 개발 동결 (2026-12-17). 이 문서는 현재 코드에 존재하는 구조를 설명하며, 모든 구성요소가 운영 검증되었다는 뜻이 아니다.

## 1. 설계 목표

NEXUS AI는 다음 원칙으로 구성된 로컬 우선 작업 공간이다.

- **로컬 우선:** 기본 추론은 로컬 Ollama를 사용하고, 유료 클라우드로 자동 전환하지 않는다.
- **실제 기록 기반:** 업무 보드·가상 사옥·상태 표시는 SQLite의 실제 작업·이벤트·승인 기록을 읽는다.
- **사람 승인:** 완료·고위험 작업·외부 발행은 사람의 명시적 승인 없이 확정하지 않는다.
- **격리와 제한:** 생성 코드·브라우저 검사는 로컬 제약 환경에서 수행하고, 허용 경로 밖의 쓰기를 차단한다.
- **정직한 상태:** 검증하지 않은 기능, 차단된 팀, 미실행 항목을 성공으로 표시하지 않는다.

## 2. 구성요소

### 2.1 Python 코어 (`nexus/`)

- `nexus/state.py`: SQLite 상태 저장소, 작업·이벤트·승인·체크포인트·기억 등.
- `nexus/task_board.py`: 로컬 HTTP 업무 보드 서버와 SQLite 보드 저장소.
- `nexus/board_engine.py`: 보드 업무를 기존 실행 엔진으로 연결하는 브리지와 실행 조정.
- `nexus/coordinator.py`, `nexus/engine.py`, `nexus/ai_dev.py`: 계획·작업 실행·검증·재개 흐름.
- `nexus/workforce.py`, `nexus/organization.py`, `nexus/staffing.py`: 37명 논리 조직, 전문팀 워크플로, 팀 등급·실행 게이트.
- `nexus/compute.py`, `nexus/local.py`, `nexus/local_ai.py`, `nexus/local_cache.py`: 로컬 모델 연결, 노드·동시성·대기·캐시 정책.
- `nexus/delivery.py`, `nexus/qa.py`, `nexus/devtools.py`, `nexus/production.py`: 결과물 생성·검사·QA·영상/산출물 검증 도구.
- `nexus/investing.py`, `nexus/business.py`, `nexus/blog_live.py`, `nexus/youtube_studio.py`, `nexus/blog_editor.py`: 전문팀별 작업 경로.
- `nexus/discord_ops.py`, `nexus/discord_setup.py`, `nexus/discord_bot.py`, `nexus/discord_gateway.py`, `nexus/discord_rest.py`, `nexus/discord_profiles.py`, `nexus/discord_cards.py`: Discord 설정·REST·Gateway·웹훅 카드·직원 프로필.
- `nexus/backup.py`, `nexus/deploy.py`, `nexus/service.py`, `nexus/failover.py`, `nexus/platform_support.py`: 백업·배포·서비스·장애 조치·플랫폼 차이 처리.
- `nexus/project_spec.py`, `nexus/project.py`, `nexus/workspaces.py`: 프로젝트 문맥·작업 폴더·범위 제한.
- `nexus/guidance.py`, `nexus/skills.py`: 제한된 지침 카드와 스킬 등록·시험·롤백.

### 2.2 웹 업무 보드와 픽셀 사옥 (`nexus/task_board_assets/`)

- `task_board.py`가 정적 자산과 JSON API를 로컬 HTTP(기본 127.0.0.1:8770)로 제공한다.
- `index.html`, `app.mjs`, `styles.css`, `scene.mjs`, `tower.mjs`, `employee-panel.mjs`, `workspace.mjs` 등이 UI를 구성한다.
- `pets/`, `pixel-world/`에 가구·타일·마스코트 자산이 포함된다. `characters/`에는 카탈로그 메타데이터(`catalog.mjs`, `manifest.json`)만 포함되고, 재배포 권한이 확인되지 않은 캐릭터 스프라이트 PNG는 공개 알파에서 제외되어 있다.
- 37명 프로필과 7개 층 표시는 `/api/office`와 보드 API의 실제 기록을 사용한다. 기록이 없으면 미확인·오프라인 상태로 표시한다.

### 2.3 로컬 AI 계층

- Ollama 서버를 로컬 호스트에서 사용한다. 예시 설정은 MASTER/CPU `127.0.0.1:11435`, WORKER/GPU `127.0.0.1:11436`를 가정한다.
- 기본 모델 예시: `qwen3:8b`(계획·일반 콘텐츠), `qwen2.5-coder:14b`(코드 생성·검수), `gemma4:12b`(선택 콘텐츠 경로). 설치된 모델은 환경마다 다를 수 있다.
- `config/desktop.example.json`에 노드·모델·동시성·타임아웃·failover 정책이 정의되어 있다.
- 모델 호출·토큰·시간은 상태 저장소에 기록한다. 기본 로컬 실행은 추가 API 비용이 0원이다.

### 2.4 격리 검사와 컨테이너

- Docker가 준비된 환경에서는 Node 문법·테스트, 정적 웹 빌드, Chromium 기반 UI 검사를 제한된 컨테이너에서 수행하도록 설계되어 있다.
- 컨테이너는 네트워크 차단, 비관리 사용자, 읽기 전용 파일 시스템, CPU·메모리·시간 제한을 목표로 한다.
- Docker가 없거나 이미지가 없으면 해당 검사는 차단·제한된다. 호스트 실행으로 우회하지 않는다.

### 2.5 Windows·Ubuntu 도구

- Windows: `.cmd` 실행 파일, Windows Credential Manager 기반 키 저장, Windows 경로·프로세스·콘솔 신호 처리.
- Ubuntu/Linux: `platform_support.py`, `service.py`, `deploy.py`, `failover.py` 등 Python 기반 서비스·배포 보조. 실제 Ubuntu 운영 배포는 미검증이다.

## 3. 데이터 흐름

1. 사용자가 업무 보드 UI 또는 CLI/API로 업무를 등록한다.
2. 보드가 SQLite에 업무를 저장하고, `board_engine`이 멱등성 키와 함께 엔진 작업을 생성·연결한다.
3. `coordinator`/`workforce`가 업무 유형과 팀 등급을 확인한다. `DISABLED`/`TEST_ONLY` 팀은 운영 경로에서 차단된다.
4. 실행 단계는 로컬 모델, 전문팀 핸들러, 검증 도구를 사용해 산출물·증거·해시를 기록한다.
5. QA/검수 결과는 반려·재작업·차단·검토 대기 상태로 보드에 반영된다.
6. 사용자가 결과를 확인·승인해야 완료로 확정된다. 승인은 정확한 결과 해시에 묶인다.
7. 가상 사옥과 API는 보드·상태 DB의 이벤트·승인·인계 기록을 읽어 표시한다.

## 4. 저장소와 경계

| 데이터 | 기본 위치 | Git 포함 |
|---|---|---|
| 상태 DB·이벤트·승인 | `.nexus/` | 제외 |
| 업무 보드 SQLite | `.nexus/task-board/board.db` | 제외 |
| 격리 시험 데이터 | `.nexus-temp/` | 제외 |
| 생성 결과물·작업 폴더 | `sandbox/` | 제외 |
| 로컬 비밀 설정 | `config/local.json`, `config/discord.json`, `config/discord-profiles.local.json` 등 | 제외 |
| 로컬 DB·로그·백업 | `*.db`, `*.sqlite`, `*.log`, `*.bak`, `.open-source-backup/` 등 | 제외 |
| 원본 소스·문서·예제 설정 | `nexus/`, `tests/`, `examples/`, `docs/`, `config/*.example.json` | 포함 |

## 5. 보안·안전 경계

- 서버는 기본적으로 `127.0.0.1` 로컬호스트에 바인딩한다.
- API 제어 토큰은 `.nexus/api-tokens.json`에 로컬로 보관하며 저장소·브라우저 번들에 포함하지 않는다.
- Discord·NVIDIA·웹훅 토큰은 환경 변수·Credential Manager·무시된 로컬 설정으로만 다룬다.
- 산출물 파일은 해시로 고정하며, 승인 후 파일 변경·누락·변조는 차단한다.
- 팀 실행 게이트는 `staffing.py`에 중앙화되어 있으며 T2는 `DISABLED`, T3·T5는 `TEST_ONLY`다.
- 격리 실행은 운영 상태·운영 작업 폴더를 차단하고 별도 격리 경로만 허용한다.

## 6. 운영 검증 상태

| 영역 | 상태 |
|---|---|
| 로컬 Windows 보드·사옥·회귀 | 로컬 스냅샷에서 검증 |
| Ubuntu 실제 배포 | NOT RUN |
| 24시간 무인 운영 | NOT RUN |
| 외부 게시·업로드 | 정책상 비활성 / NOT RUN |
| 실제 투자 거래 | 정책상 미지원 / 실주문 0 |
| Discord 전체 실행 흐름 | PARTIAL |
| T2 운영 실행 | DISABLED |

자세한 결함과 제한은 [KNOWN_ISSUES.md](KNOWN_ISSUES.md), [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md)를 참고한다.
