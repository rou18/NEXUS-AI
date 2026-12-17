# Windows 통합 실행 관리자

설치 폴더의 `Start-NEXUS-All.cmd` 또는 바탕화면의 **NEXUS AI - Start**를 열면 기본 환경을 복구한다. **NEXUS AI - Status**에서 서비스별 응답, 포트, PID, PATH 탐색 결과와 저장된 작업 수를 확인할 수 있다. **Stop**은 이번 관리자가 소유권을 확인한 프로세스만 종료한다. 이미 실행 중이던 서비스와 공유 Docker·Ollama는 보존된다.

| 시작 방식 | 대상 |
| --- | --- |
| 기본 실행 | Docker, 로컬 Ollama, NEXUS API, 대화 콘솔, Team Office |
| `Start-NEXUS-All.cmd -Mode Full` | 기본 대상과 독립 자기개선, 명시적으로 구성한 연동 |
| `Start-NEXUS-All.cmd -Mode Unattended` | 대화창 없이 Docker, Ollama, API, 독립 자기개선과 구성된 연동 |
| `Start-NEXUS-All.cmd -Mode Development` | Docker, Ollama, API, 독립 자기개선, Team Office |

새로 여는 관리형 대화 콘솔에서는 자기개선 워커를 중복 실행하지 않는다. 독립 엔진은 전용 모드에서 기동된다. Ollama 상태 확인은 모델을 로드하지 않는다. Gemini·Codex는 설치·상태 확인 후 명시적으로 대화형 CLI를 열 수 있으며 프롬프트를 자동 전송하지 않는다. Grok은 예비 상태로 둔다. 계정별 사용량과 서버 측 권한은 로컬 상태만으로 확정할 수 없다.

## 운영 명령

설치 폴더의 PowerShell에서 아래처럼 실행한다. 각 명령은 현재 프로세스에만 RemoteSigned 정책을 적용한다.

```powershell
powershell -NoProfile -ExecutionPolicy RemoteSigned -File .\NEXUS-Manager.ps1 -Action Repair -Service api
powershell -NoProfile -ExecutionPolicy RemoteSigned -File .\NEXUS-Manager.ps1 -Action Open -Service gemini
powershell -NoProfile -ExecutionPolicy RemoteSigned -File .\NEXUS-Manager.ps1 -Action SaveLayout
powershell -NoProfile -ExecutionPolicy RemoteSigned -File .\NEXUS-Manager.ps1 -Action RestoreLayout
powershell -NoProfile -ExecutionPolicy RemoteSigned -File .\NEXUS-Manager.ps1 -Action EnableAutoStart
powershell -NoProfile -ExecutionPolicy RemoteSigned -File .\NEXUS-Manager.ps1 -Action DisableAutoStart
```

`Repair`는 지정한 서비스만 다루고, 정상 서비스를 재사용한다. 관리자 소유권은 Windows 부팅 ID·PID·프로세스 생성 시각·실행 파일 경로로 확인한다. 권한 거부, 포트 충돌, 불명확한 외부 프로세스는 상태에 표시된다. 설정은 `config/manager-services.json`에 있다. Discord 봇 또는 n8n 연동은 `config/manager-integrations.local.json`에서 해당 ID에 실제 Windows 서비스 이름 `ServiceName` 또는 `Executable`·`WorkingDirectory`·`Arguments`를 지정한다. n8n의 기본 확인 포트는 5678이다. `AllowStart`의 기본값은 false다. 기존 워크플로 시작이 비용을 발생시키지 않음을 운영자가 확인한 연동만 true로 설정한다. 토큰은 여기에 넣지 않는다.

## 재부팅 및 승인

관리자는 SQLite를 읽기 전용으로 열어 계획·승인·체크포인트와 API 대기열을 조사한다. 복구 가능 표시는 검토할 근거가 있다는 뜻이다. 실패 작업을 재실행하거나 긴급 중단을 해제하지 않는다. 독립 자기개선은 별도로 승인된 작업을 실행할 수 있으므로, 보류 중인 자동 업무나 부팅 간 체크포인트 변경이 있으면 해당 시작 경로를 차단한다.

`ArmBootCheck`는 현재 부팅 기준선을 저장하고 다음 로그인에서 수동적인 일회 확인을 예약한다. `EnableAutoStart`는 별도의 무인 서비스 시작 옵션이다. 실제로 부팅 ID가 바뀐 뒤 기록된 결과는 NEXUS 상태 폴더의 `execution-manager/last-reboot-verification.json`에 남는다. 부팅 직후의 서비스 관찰과 실제 Start 결과는 별도이며, Start 결과는 `last-start.json`에 있다. 종료 전 Stop 또는 SaveLayout을 실행하면 확인 가능한 창의 모니터별 위치가 저장된다. 사라진 모니터의 창은 사용 가능한 작업 영역으로 복원한다.

부팅 간 내용 변경이 보고되면 `NEXUS-Status.cmd -Json`으로 작업을 검토한다. 검토한 현재 `checkpoint_sha256` 값으로 `-Action AcknowledgeBoot -Digest 값`을 실행하면 부팅 비교에 따른 보류만 확인 처리한다. STOP이나 작업별 승인 대기는 유지된다. 월별 `events-YYYY-MM.jsonl`에는 실행·종료 결과 분류가 남는다.

배포 묶음에서 `python install_manager.py --root "설치 경로"`로 변경 예정 파일을 확인하고 `--apply`를 붙이면 적용된다. 설치본에 대화창 내장 자기개선이 있으면 기존 launcher.py를 백업하고 관리형 대화에 한해 이를 비활성화한다. 기존 Run-NEXUS.cmd 동작과 P0 실패 복구 엔진은 유지한다.
