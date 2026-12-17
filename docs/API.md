# PHASE 1 제어 API 계약

`python -m nexus.api --config config/desktop.example.json --port 8765`로 시작합니다.
주소는 `http://127.0.0.1:8765`. 모델은 HTTP 처리 스레드와 분리된 단일 작업 큐에서 실행합니다.
API는 local/mock만 허용합니다. NVIDIA와 Codex는 별도 명시적 CLI 경로이며 API가 자동 호출하지 않습니다.

## 인증과 PHASE 2 연결

`.nexus/api-tokens.json`에 view/control 토큰을 별도로 생성하고 Windows 사용자 전용 파일 권한을 적용합니다.
`Authorization: Bearer <token>`이 필요합니다. GET은 둘 다, POST는 control만 허용합니다.
토큰은 저장소/생성된 웹 파일/로그/채팅에 복사하지 마세요. PHASE 2의 신뢰된 로컬 서버가 이 파일을 직접 읽고
자체 사용자 인증을 거쳐 호출하는 방식으로 연결해야 합니다. 일반 미리보기 JS에 control 토큰을 넣지 않습니다.
다른 출처의 브라우저 호출/CORS/잘못된 Host는 거부합니다. UI를 다른 포트에서 직접 연결하도록 보안을 해제하지 마세요.
현재 서버는 UI 파일을 제공하지 않습니다. 동일 출처의 신뢰된 UI 제공 방식은 CH02에서 구현할 대상입니다.

| 메서드·경로 | 내용/입력 |
|---|---|
| GET /v1/status | stopped, 상태별 작업 수, 최근 100개 큐 작업 |
| GET /v1/tasks | 최근 100개 작업 |
| GET /v1/tasks/{id} | 목표/상태/계획/증거/다음 조치 |
| GET /v1/agents | worker, validator, critic, broker의 실제 작업 상태 |
| GET /v1/events?after=0&limit=100&task={id} | task 선택, limit 1..200, next_cursor/has_more |
| GET /v1/usage | 누적 클라우드 예약 호출·토큰, 로컬 호출·토큰; 공급자 잔액 아님 |
| GET /v1/approvals | 미소비 승인 요청 |
| GET /v1/desktop | 모니터 좌표/가상 화면/입력 유휴 시간; 창 제목 없음 |
| POST /v1/tasks | {"goal":"요청"}, 202와 task_id/job_id |
| POST /v1/tasks/{id}/resume | {} — 명시적 재개 |
| POST /v1/tasks/{id}/rollback | {} — 충돌 검사 후 되돌리기 |
| POST /v1/projects/{id}/accept-plan | {"hash":"plan_hash"} — 현재 프로젝트 계획 승인, 실행은 별도 resume |
| POST /v1/projects/{id}/accept-result | {"hash":"result_hash"} — 검사 후 현재 파일 해시가 일치하는 결과 확인 |
| POST /v1/approvals/{id} | {"hash":"대기 행동의 SHA-256"}, 승인 후 별도 resume |
| POST /v1/stop | {} — 긴급 중단, 대기 작업 취소 |
| POST /v1/clear-stop | {} — 실행 종료 후 해제, 자동 재개 없음 |
| POST /v1/desktop/inspect | {"hwnd":정수,"pid":정수}, 지정 비관리자 창의 구조만 조회 |

POST는 application/json, 최대 32KiB. 클라이언트가 작업 폴더/공급자/명령/모델 설정을 넘길 수 없습니다.
잘못된 입력 400, 인증 실패 401, 출처/Host 실패 403, 미등록 경로 404, 정책/상태 충돌 409입니다.
clear-stop이 409이면 현재 작업 종료를 기다렸다가 다시 요청합니다. 새 작업도 STOP 중에는 차단됩니다.

## 큐·재시작·이벤트

큐는 SQLite에 저장하며 최대 100개 대기/실행, 작업당 활성 항목 1개입니다.
접수 시 작업 폴더를 고정합니다. 다른 폴더로 서비스가 재시작되면 해당 작업을 차단합니다.
비정상 종료 당시 running 큐 항목은 interrupted로 보존하고 명시적 재개를 요구합니다.
저장된 PLAN_REVIEW/REVIEW_REQUIRED는 유지하고, 실행 중인 작업은 BLOCKED로 표시합니다.
대기 queued는 재시작 후 실행할 수 있으나 STOP으로 취소한 작업은 자동 복원하지 않습니다.
CLI와 API는 같은 runner 잠금을 사용합니다. 충돌 시 큐 항목만 중단하며 다른 실행의 상태를 덮어쓰지 않습니다.

이벤트 원본은 SQLite events이며 seq가 증가합니다. next_cursor를 저장하고 다음 조회의 after에 사용하세요.
has_more면 즉시 다음 페이지를 읽고, 아니면 약 0.5~1초 후 조회하면 됩니다. 연결 복구도 같은 cursor부터 시작합니다.
이는 커서 폴링이며 WebSocket 구현이라고 부르지 않습니다. 렌더링은 요청/모델 대기와 분리해야 합니다.

주요 type: TASK_CREATED, TASK_ASSIGNED, TASK_STARTED, TASK_PROGRESS, TOOL_EXECUTED,
REVIEW_RESULT, REWORK_REQUIRED, TEST_RESULT, APPROVAL_REQUIRED, CHECKPOINT_CREATED,
TASK_COMPLETED, TASK_BLOCKED, TASK_FAILED, TASK_ROLLED_BACK, SYSTEM_STOPPED, SYSTEM_READY, AUDIT_EVENT.
진행률 숫자는 제공하지 않습니다. agent_id는 사건에 따라 null일 수 있습니다.
UI는 실제 agents.id와 사건을 사용하고 존재하지 않는 역할을 실행 중으로 꾸미지 않습니다.
`TEAM_ACTIVITY`는 실제 팀 작업의 부모 task ID, 실행 ID, 에이전트 ID, 모델, 담당 업무, 상태 및 결과를 전달합니다. `/v1/agents`는 기존 네 역할과 최근 팀 실행의 담당자를 함께 제공합니다. `reported_at`은 각 팀원의 마지막 보고 시각입니다. Windows 팀 사무실은 같은 SQLite 기록의 최근 12회 실행을 조회합니다.
스키마: [event](schemas/event.schema.json), [task](schemas/task.schema.json), [plan](schemas/plan.schema.json), [skill](schemas/skill.schema.json).

## 프로젝트 상태와 승인

프로젝트 부모는 kind=project이며 project_spec, project_plan, plan_hash, step_cursor, children을 제공합니다.
PLAN_REVIEW → accept-plan → READY → resume → RUNNING → REVIEW_REQUIRED → accept-result → COMPLETED 순서입니다.
자식 작업의 COMPLETED는 해당 단계의 검사 통과만 뜻합니다. 원래 목표의 전체 완료가 아닙니다.
NEEDS_INPUT은 요청 구체화가 필요함을 뜻합니다. 계획을 만들지 못한 BLOCKED는 명시적 resume으로 재계획할 수 있습니다.
최종 결과는 result_files/result_hash에 묶입니다. 확인 후 변경된 파일은 완료 승인을 거부합니다.
CH02는 알려진 미구현 연결/제어 기능 때문에 전체 완료 확인을 거부합니다.
프로젝트 전체 rollback은 거부됩니다. 개별 자식 롤백은 최신 순서로 확인하고, 실행 재개에는 부모 ID를 사용하세요.
승인용 POST는 제어 권한만 사용할 수 있고 모델 출력은 이 승인을 대신하지 못합니다.
