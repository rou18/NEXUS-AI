# 제3자 고지 및 라이선스 정보 (THIRD-PARTY NOTICES)

> 최종 갱신: 2026-12-17 (KST)  
> 공개 저장소: <https://github.com/rou18/NEXUS-AI>  
> **라이선스: MIT License** — 프로젝트 소유자 최종 승인에 따라 확정되었다. 전체 라이선스 본문은 루트의 [`LICENSE`](LICENSE)에 있다.

## 1. 프로젝트 라이선스

- 프로젝트 소유자가 권리를 보유한 소스 코드, 문서, 설정 예제, 시험, 프로젝트 생성 자산(Pillow 기반으로 직접 작성한 타일·가구·마스코트·소품·UI 아이콘 등)에는 **MIT License**가 적용된다.
- 저작권자 표기: `Copyright (c) 2026 rou18`
- 공개 알파에 포함되지 않은 자산에는 이 저장소의 MIT License가 적용되지 않는다. 해당 자산은 비공개 저장소와 로컬 백업에만 보존되어 있다.
- 이 저장소의 소프트웨어는 어떠한 보증도 없이 "있는 그대로" 제공된다. 자세한 내용은 `LICENSE`를 확인한다.

## 2. 공개 알파에 포함된 프로젝트 콘텐츠

| 대상 | 위치 | 비고 |
|---|---|---|
| Python 코어·도구·시험 | `nexus/`, `tools/`, `tests/` | 프로젝트용으로 작성된 코드. Python 표준 라이브러리 중심 |
| 웹 업무 보드 UI 코드 | `nexus/task_board_assets/` (`.mjs`, `.html`, `.css`) | 프로젝트용으로 작성된 UI 코드. 외부 CDN·외부 폰트 파일 없음 |
| 타일·가구·마스코트·아이콘 | `nexus/task_board_assets/pixel-world/`, `pets/`, 아이콘 PNG | Pillow 기반 생성 스크립트로 직접 작성한 프로젝트 자산 |
| 픽셀 자산 빌드 스크립트 | `tools/build_*.py` | 프로젝트용 생성·패킹 스크립트 |
| 예제 코드 | `examples/` | 프로젝트 내 로컬 예제·시험용 |
| 문서·설정 예제·커뮤니티 템플릿 | 루트 문서, `docs/`, `config/*.example.json`, `.github/` | 프로젝트 소유자가 작성한 문서와 안전한 예제 |

`nexus/task_board_assets/characters/catalog.mjs`와 `manifest.json`에는 프로젝트가 작성한 캐릭터 이름·구조·해시 메타데이터만 포함된다. 캐릭터 스프라이트 PNG는 공개 알파에 포함되지 않는다.

## 3. 재배포 권리가 확인되지 않아 공개 대상에서 제외한 자산

다음 항목은 재배포 권한이나 생성 도구 약관이 확인되지 않았거나 외부 라이선스가 불명확해 **공개 저장소에서 제외**했다. 원본 파일은 기존 비공개 저장소(`rou18/AI-Ag`의 `open-source/public-alpha`, 기준 커밋 `4d03695f5db8dc62704bcd0245a113787eb97d16`)와 로컬 백업에 보존되어 있다.

- **생성 픽셀 캐릭터 스프라이트**: `nexus/task_board_assets/characters/*/`의 PNG 프레임·시트·스킨 이미지(총 4,366개). Codex 내장 이미지 도구로 생성된 자산이며, 생성 도구 출력물의 재배포 조건이 확인되지 않았다.
- **HQ 캐릭터**: `HQ-0` 스프라이트와 `art-source/highres/HQ.png`. 사용자가 본인의 Minecraft 스킨이라고 제공한 사진의 정체성을 참고해 제작된 것으로 기록되어 있으며, 원본 사진과 제3자 스킨 파일은 저장소에 포함되지 않았다. 소유권·재배포 권한이 별도로 확인되지 않았다.
- **고해상도 캐릭터 제작 원본**: `art-source/highres/`의 PNG 7개와 `README.md`. 코드 생성 도구 출력물의 이용 조건이 확인되지 않았다.
- **라이선스 불명확 외부 스킬 기반 지침 2종**: `nexus/guidance.py`의 `doc-coauthoring` 및 `web-design-guidelines` 요약 카드. 원본 프로젝트의 폴더별 라이선스가 불명확해 공개본에서는 제외했다.
- **외부 기사 인용·합성 음성·영상·스크린샷·내부 시험 증거**: `docs/evidence/**`, `docs/screenshots/**`. 외부 기사 인용은 원문 라이선스가 `UNKNOWN`, Windows SAPI 합성 음성은 상업적 이용 가능 여부가 `UNVERIFIED`로 기록되어 있다.
- **참고용 외부 자료**: 사용자가 참고용으로 제공한 Minecraft 스킨 사진, 첨부 캐릭터 모음 원본, 외부 스킬 원본 파일·스크립트·훅. 저장소에 원본이 포함되지 않으며 공개 대상에서도 제외했다.
- **내부 문서·로컬 설정·런타임 데이터**: 내부 핸드오프·진행 문서, 실제 `config/discord.json`, `config/discord-profiles.local.json`, `config/browser.local.json`, `.nexus/`, `.nexus-temp/`, `sandbox/`, DB·로그·백업.

## 4. 공개본에 남은 외부 개념 참고 및 출처

`nexus/guidance.py`는 라이선스가 확인된 외부 스킬 프로젝트의 **개념만 참고해 NEXUS용으로 새로 작성한 짧은 한국어 지침 카드 6개**를 제공한다. 외부 스킬의 원본 파일·스크립트·훅은 저장소에 포함되지 않으며 런타임에 실행되지 않는다.

| 출처 | 관련 지침 카드 | 원본 라이선스 기록 | 공개 처리 |
|---|---|---|---|
| `obra/superpowers` | systematic-debugging, test-driven-development, writing-plans, verification-before-completion | MIT (원본 LICENSE 포함 기록) | 개념 참고, 출처 표기. 원본 파일 미포함 |
| `anthropics/skills` | frontend-design | Apache-2.0 (원본 LICENSE.txt 기록) | 개념 참고, 출처 표기. 원본 파일 미포함 |
| `vercel-labs/agent-skills` | react-best-practices | MIT (메타데이터 기록) | 개념 참고, 출처 표기. 원본 파일 미포함 |
| `anthropics/skills` | doc-coauthoring | 폴더별 라이선스 불명확 | **공개 제외** (요약 카드 제거) |
| `vercel-labs/agent-skills` | web-design-guidelines | 폴더별 라이선스 불명확 | **공개 제외** (요약 카드 제거) |

## 5. 외부 소프트웨어 및 서비스 (저장소에 재배포되지 않음)

아래 항목은 사용자의 환경에서 별도로 설치하거나 호출하는 외부 구성요소다. 저장소에 바이너리나 소스가 포함되지 않으며, 각 구성요소의 라이선스와 약관을 사용자가 준수해야 한다.

| 구성요소 | 용도 | 저장소 포함 여부 |
|---|---|---|
| Python 3.12+ | 런타임 | 미포함 |
| Ollama 및 로컬 모델 | 로컬 AI 추론 | 미포함 |
| Node.js | 프런트엔드 시험·격리 검사 | 미포함 |
| Docker 이미지(Node/Chromium 기반) | 격리 검사 환경 | 미포함(로컬에서 별도 구성) |
| Playwright / Chromium | 브라우저 자동 검사 | 미포함 |
| FFmpeg / FFprobe | 영상 인코딩·검증 | 미포함 |
| Windows 시스템 폰트(Malgun Gothic 등)·SAPI | 글꼴 렌더링·음성 합성 | 미포함(런타임 참조) |
| Discord API/Webhooks | Discord 연동 | 미포함(사용자 설정) |
| NVIDIA API(선택) | 선택적 클라우드 경로 | 미포함(사용자 키 필요) |
| GitHub | 저장소·이슈·PR·토론 | 해당 없음 |

FFmpeg, Docker 이미지, 시스템 폰트, Ollama 모델 등의 라이선스는 각 배포본의 조건을 따른다. 이 프로젝트는 해당 바이너리를 재배포하지 않는다.

## 6. 자산·권리 관련 문의

라이선스나 자산 재배포 권한에 관한 문의는 저장소 이슈 또는 소유자에게 비공개로 연락한다. 민감한 정보나 권리 증빙 자료를 공개 이슈에 올리지 않는다. 보안 문제는 [SECURITY.md](SECURITY.md)의 비공개 신고 절차를 따른다.
