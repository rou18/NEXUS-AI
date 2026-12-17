# 브라우저 QA — Chrome DevTools MCP 1.16.0

`tools/browser_qa/run.py`는 컨테이너에서 실행 중인 로컬 앱 하나를 **실제 Chrome**으로 열어
DOM·콘솔·네트워크·스크린샷을 기록하고, `nexus/browser_qa.py`의 결정적 규칙으로 통과/실패를
판정한다. 규칙은 브라우저 없이 `tests/test_browser_qa.py`로 검증한다.

## 전제 (중복 설치 금지)

| 항목 | 확인 |
| --- | --- |
| Chrome | 설치된 Chrome, **격리 프로필**과 `--remote-debugging-port=9222` |
| chrome-devtools-mcp | **1.16.0** (이미 설치된 것을 재사용, 재설치하지 않음) |
| 대상 앱 | Docker 등 로컬 컨테이너/서버. 호스트에서 생성 코드를 직접 실행하지 않음 |
| 네트워크 | `--allowedUrlPattern`으로 루프백 대상만 허용. 개인 프로필·외부 사이트 금지 |

MCP 서버 경로는 `--mcp-bin` 또는 `CHROME_DEVTOOLS_MCP_BIN`로 넘긴다. 이 저장소는 MCP
패키지를 추적하지 않는다(도구 중복 설치 방지). 예시 경로:

```
.nexus-temp/s30/tools/mcp/node_modules/chrome-devtools-mcp/out/Default/gen/src/bin/chrome-devtools-mcp.js
```

## 절차

1. 격리 Chrome을 띄운다(전용 `--user-data-dir`, headless).

```bash
chrome.exe --headless=new --remote-debugging-port=9222 \
  --user-data-dir="<절대경로>/.nexus-temp/browser-qa-profile" \
  --no-first-run --no-default-browser-check --disable-gpu about:blank
```

2. 정상 앱을 검사한다(등록 폼 상호작용 포함).

```bash
python tools/browser_qa/run.py \
  --base http://127.0.0.1:8899 --name normal --interact \
  --allowed 'http://127.0.0.1:8899/*' \
  --mcp-bin <chrome-devtools-mcp.js> \
  --evidence .nexus-temp/browser-qa/evidence
```

3. 같은 드라이버로 결함 앱을 검사한다(상호작용 없이). QA가 **실패를 실제로 검출**하는지 본다.

```bash
python tools/browser_qa/run.py \
  --base http://127.0.0.1:8898 --name error \
  --allowed 'http://127.0.0.1:8898/*' \
  --mcp-bin <chrome-devtools-mcp.js> \
  --evidence .nexus-temp/browser-qa/evidence
```

4. Chrome을 종료한다. 컨테이너·보드·Ollama는 재시작하지 않는다.

## 판정 규칙

| 검사 | 통과 조건 |
| --- | --- |
| `navigation` | `Successfully navigated` |
| `dom_expense_form` | `#expense-form` 존재, 필드 `date/category/amount/memo` 포함 |
| `dom_filter_form` | `#filter-date` 존재 |
| `dom_month_input` | `input[type=month]` 1개 이상 |
| `no_page_console_errors` | error/assert 없음 (favicon 404만 예외) |
| `no_page_http_errors` | 4xx/5xx 없음 (favicon 404만 예외) |
| `screenshot_saved` | PNG 시그니처 + 0바이트 초과 |
| `ui_registers_expense` | `--interact`일 때만: 실제 폼 등록 후 행 1개 이상, 금액 값 확인 |

알려진 함정(수정됨, 회귀 방지):

- 스크린샷 파일명에 포트 콜론(`:`)을 쓰면 Windows에서 불법 경로가 되어
  `Page.captureScreenshot`이 타임아웃된다 → `screenshot_name()`이 정규화한다.
- `new_page` 목록의 첫 줄이 새 페이지가 아닐 수 있다 → `page_id()`가 대상 URL의
  가장 최근 페이지를 고른다.
- 금액은 `<input value>`에 있어 `innerText`로는 보이지 않는다 → `value`를 함께 읽는다.

## 증거

실행마다 `--evidence` 폴더에 `mcp-<name>.json`과 PNG를 남긴다. JSON에는 MCP 서버 정보,
Chrome 버전, 페이지 id, DOM/콘솔/네트워크 원문, 검사 목록, 스크린샷 경로/바이트 수, MCP 종료
코드가 들어 있다. 종료 코드는 **모든 검사 통과 시 0, 실패 시 1**이다.
