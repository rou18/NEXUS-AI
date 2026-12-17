# NEXUS AI 프로젝트 동결 선언 (PROJECT FREEZE)

- **동결 시행일:** 2026-12-17 (KST)
- **기준 소스:** `feat/nexus-v2-p0` / `39f3d66` 및 SPRINT 57까지의 미커밋 작업 트리
- **PROJECT STATUS:** DEVELOPMENT FROZEN
- **RELEASE STATUS:** PUBLIC ALPHA
- **MAINTENANCE STATUS:** COMMUNITY DRIVEN
- **OWNER DEVELOPMENT:** SUSPENDED
- **EXTRA COST:** 0 KRW
- **공개 저장소:** <https://github.com/rou18/NEXUS-AI> (MIT License)
- **기존 비공개 저장소:** `rou18/AI-Ag` — PRIVATE로 보존, 기존 이력·브랜치 변경 없음

## 1. 동결 범위

프로젝트 소유자의 결정에 따라 NEXUS AI의 **모든 신규 기능 개발을 무기한 중단**한다. 기존 기능 개선, 결함 수정, UI·디자인 변경, 추가 비용이 발생하는 작업도 동결 기간에는 수행하지 않는다.

허용되는 작업은 보존, 보안 감사, 문서 정리, 비밀정보 제거, 오픈소스 공개 준비, 소유자 승인에 따른 저장소 정리로 한정한다.

## 2. 동결 시점의 확인 내용

- 실행 중이던 NEXUS 시험 보드 서버(로컬 포트 8775)를 정상 종료했다.
- NEXUS 자동 모니터 작업(`NEXUS-INFRA-Monitor`)을 비활성화하고, 실행 중이던 NEXUS 터널·모니터 프로세스를 종료했다.
- NEXUS 전용 Discord 봇은 실행 중이지 않았다.
- 공용 Ollama 모델 서버와 다른 프로젝트(예: 별도 relay)의 서비스는 임의로 종료하지 않았다.
- 미완료 업무와 실행 상태를 로컬 증거로 기록했다.
- 기존 데이터베이스, 결과물, 미커밋 소스, 전체 Git 이력을 로컬 백업했다.
- MASTER/WORKER의 개발 환경 설정과 로컬 모델 환경은 보존했다.

## 3. 보존 원칙

- 기존 개발 성과와 증거를 임의로 삭제하지 않는다.
- 기존 브랜치와 커밋 이력은 강제 푸시·삭제로 파괴하지 않는다.
- 인증정보와 개인정보는 Git과 공개 저장소에서 제외한다.
- 검증되지 않은 기능을 정상 작동한다고 표시하지 않는다.
- 외부 서비스 자동 게시, 실제 거래, 운영 배포는 수행하지 않는다.
- 프로젝트 소유자 최종 승인(2026-12-17)에 따라 보안 검증을 통과한 공개 전용 소스만 신규 `rou18/NEXUS-AI` 저장소에 MIT License로 공개했다.
- 기존 `rou18/AI-Ag` 저장소는 PRIVATE로 영구 보존하고 기존 브랜치·이력·태그를 변경하지 않는다.

## 4. 보안·공개 전환 규칙

- 저장소 공개 전에 작업 트리, 모든 브랜치·태그, Git 전체 이력, 첨부 자산의 보안 감사를 완료해야 한다.
- 실제 설정 파일은 공개하지 않고 안전한 예제 설정 파일만 제공한다.
- 라이선스가 불분명하거나 재배포 권한이 없는 자산은 공개 대상에서 제외하고 비공개 저장소와 로컬 백업에 보존한다.
- 공개 저장소에는 공개 전용 단일 커밋만 포함하며, 기존 비공개 브랜치·태그·전체 Git 이력·내부 이슈·민감 첨부는 이전하지 않는다.
- 기존 이력에 개인정보 또는 민감 정보가 남아 있는 경우, 이력 정리는 별도 승인 없이 수행하지 않는다.

## 5. 동결 기간에 하지 않는 일

- 신규 기능 개발, 기존 기능 개선, 결함 수정
- UI·캐릭터·맵·에셋·레이아웃 등 디자인 변경
- 추가 비용이 드는 API·서비스·인프라 결제
- 실제 게시·업로드·거래·운영 배포
- 운영 데이터 삭제 또는 공개 저장소로의 비밀정보 포함

## 6. 종료 조건

최종 보고서 `docs/FINAL_OPEN_SOURCE_TRANSITION_REPORT.md`와 `docs/FINAL_PUBLIC_RELEASE_REPORT.md`에 실제 수행 결과와 미완료 사항을 기록하고, 소유자의 추가 개발 지시가 없는 한 개발 동결 상태를 유지한다.

**PROJECT STATUS: DEVELOPMENT FROZEN**  
**RELEASE STATUS: PUBLIC ALPHA**  
**MAINTENANCE STATUS: COMMUNITY DRIVEN**  
**OWNER DEVELOPMENT: SUSPENDED**  
**EXTRA COST: 0 KRW**
