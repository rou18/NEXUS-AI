# 이 PC의 Docker 사용 — 2026-11-19

Docker는 NEXUS가 작성한 코드의 임시 검사 환경이다. 모델이나 전체 서비스를 클라우드에 배포한 것이 아니다.

| 로컬 이미지 | 용도 | 확인한 크기 |
|---|---|---|
| 고정 Node 26 Alpine 이미지 | JS 문법 검사, 실제 node:test, 정적 웹 빌드 | 약 63 MB |
| nexus-browser:phase1 | Node와 Chromium으로 화면 초기화·실제 버튼 동작 검사 | 약 391 MB |

Node ID: `sha256:8996bb5821d62a8fd9bb27c1cb07462f3fdce6e47d640c6a881ead0b064ce216`.
브라우저 ID: `sha256:a30a783583b4ad7ed31672e90874c8942652b14944e47900b929c0a6251b73b5`.
설정은 이미지 ID로 고정되며 작업 중 새 이미지를 내려받지 않는다(`--pull=never`).

검사할 때만 `nexus-check-*` 컨테이너를 만든다. 코드 사본을 `/project`, 신뢰된 검사 도구를 `/tools`에 읽기 전용으로 연결한다.
검사 후 컨테이너는 자동 삭제한다(`--rm`). 이미지에 사용자의 최신 프로젝트 전체를 굽거나 Docker Hub에 업로드하지 않는다.
2026-11-19 검사 전 확인 시 남아 있는 NEXUS 검사 컨테이너는 없었다.

- 외부 네트워크 차단(`--network=none`). 브라우저 자동 검사의 통신은 같은 컨테이너 내부 loopback으로만 이루어진다.
- 비관리 사용자, 읽기 전용 파일 시스템, 추가 권한 금지. 임시 파일은 64 MB의 `/tmp`에만 기록한다.
- CPU 1개, Node 메모리 256 MB, 브라우저 메모리 512 MB, 실행 60초 상한.
- Windows 사용자 폴더, API 키, NEXUS 제어 토큰, Docker 소켓은 컨테이너에 넣지 않는다.
- 화면 동작 검사의 가짜 전송 자료는 검사 전용이다. 실제 API 인증/운영 연결을 증명하는 것으로 표시하지 않는다.

Ollama 로컬 모델 서버(127.0.0.1:11435)와 NEXUS Python 제어 API(127.0.0.1:8765)는 Windows에서 따로 실행된다.
AMD GPU 추론은 Ollama가 담당한다. Docker 이미지에 CUDA 추론 서버를 설치한 구조가 아니다.
NEXUS의 기본 실행은 로컬 모델이며 NVIDIA/Codex/유료 API로 자동 전환하지 않는다.

별도로 기존 `local_ai_db` 컨테이너(`postgres:15-alpine`)가 실행 중이다. PostgreSQL 5432 포트와
`/var/lib/postgresql/data` 영구 볼륨을 사용한다. 이번 NEXUS 코어는 Windows의 SQLite 상태 저장소를 사용하므로
이 PostgreSQL 컨테이너를 새로 생성·변경하거나 NEXUS 운영 데이터 저장소로 연결하지 않았다.
