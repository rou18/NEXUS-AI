"""NEXUS 2.0: real blog-editor control with human-approved publishing.

The fill action drives a real Chrome instance against a real WordPress block
editor, writes the draft through the editor's own data store, reads it back, and
saves a screenshot. It never clicks Publish. The publish action runs only after a
live human approval for the exact draft hash has been consumed. External sites
require an explicit opt-in; the default target is an ephemeral WordPress
Playground instance, so no external account or site is modified.
"""
import base64
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from . import web_research
from .business import _check_tool, _validate_workspace_path
from .organization import ensure_schema, profile
from .publishing import _safe_rel, _write_atomic
from .state import Blocked, digest

DEFAULT_EDITOR_URL = ('https://playground.wordpress.net/'
                      '?url=/wp-admin/post-new.php&mode=seamless&login=yes')
PLAYGROUND_HOST = 'playground.wordpress.net'
MAX_SCREENSHOT_BYTES = 4_000_000


class EditorDriverError(Blocked):
    """The driver failed, but it may already have clicked Publish."""

    def __init__(self, message, observed=None):
        super().__init__(message)
        self.observed = observed if isinstance(observed, dict) else {}


def _editor_config():
    path = Path(__file__).resolve().parent.parent / 'config/blog-editor.local.json'
    value = {}
    if path.is_file():
        try:
            value = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            raise Blocked('블로그 편집기 설정을 읽을 수 없습니다') from exc
        if not isinstance(value, dict):
            raise Blocked('블로그 편집기 설정 형식이 올바르지 않습니다')
    url = os.environ.get('NEXUS_BLOG_EDITOR_URL') or value.get('url') or DEFAULT_EDITOR_URL
    safe = web_research.validate_public_url(url)
    if urlsplit(safe).scheme != 'https':
        raise Blocked('블로그 편집기는 https 공개 주소만 사용할 수 있습니다')
    headless = value.get('headless', True)
    if not isinstance(headless, bool):
        raise Blocked('headless 설정은 true/false여야 합니다')
    timeout = value.get('timeout_ms', 180_000)
    if type(timeout) is not int or not 30_000 <= timeout <= 180_000:
        raise Blocked('편집기 시간 제한은 30000~180000ms여야 합니다')
    expected_site = value.get('expected_site_url')
    if expected_site is not None:
        expected_site = web_research.validate_public_url(expected_site)
        if urlsplit(expected_site).scheme != 'https':
            raise Blocked('expected_site_url은 https 주소여야 합니다')
    expected_user = value.get('expected_user')
    if expected_user is not None and (not isinstance(expected_user, str)
                                      or not 1 <= len(expected_user) <= 120):
        raise Blocked('expected_user 설정이 올바르지 않습니다')
    origin = '{0.scheme}://{0.netloc}'.format(urlsplit(safe))
    return {'url': safe, 'origin': origin, 'headless': headless, 'timeout_ms': timeout,
            'publish_enabled': value.get('publish_enabled') is True,
            'chrome': value.get('chrome'),
            'expected_site_url': expected_site,
            'expected_user': expected_user}


def _node():
    found = shutil.which('node')
    if not found:
        raise Blocked('실제 편집기 제어에는 Node.js가 필요합니다')
    return found


def _chrome(value=None):
    candidates = [value] if value else []
    candidates += [os.environ.get('NEXUS_CHROME'),
                   r'C:/Program Files/Google/Chrome/Application/chrome.exe',
                   r'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe',
                   '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
                   shutil.which('google-chrome'),
                   shutil.which('chromium'),
                   shutil.which('chromium-browser')]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return str(Path(candidate))
    raise Blocked('실제 편집기 제어에는 설치된 Chrome이 필요합니다')


def _driver_environment():
    keep = ('SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'PATH', 'HOME', 'USERPROFILE',
            'LOCALAPPDATA', 'APPDATA', 'PROGRAMFILES', 'PROGRAMFILES(X86)')
    return {key: value for key, value in os.environ.items() if key.upper() in keep}


def _read_draft(root, draft_path, project_id, task_id):
    draft_rel, target = _safe_rel(root, draft_path)
    if not target.is_file() or target.stat().st_size == 0:
        raise Blocked('게시 초안 파일이 없습니다: ' + draft_rel)
    try:
        draft = json.loads(target.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise Blocked('게시 초안 JSON을 읽을 수 없습니다') from exc
    if not isinstance(draft, dict) or draft.get('status') != 'DRAFT_NOT_PUBLISHED':
        raise Blocked('실제 편집기에는 작성된 초안(DRAFT_NOT_PUBLISHED)만 넣을 수 있습니다')
    if draft.get('project_id') != project_id or draft.get('task_id') != task_id:
        raise Blocked('게시 초안이 이 프로젝트/작업과 일치하지 않습니다')
    for field in ('title', 'body', 'platform', 'slug'):
        if not isinstance(draft.get(field), str) or not draft[field].strip():
            raise Blocked('게시 초안 필수 값이 없습니다: ' + field)
    data = target.read_bytes()
    return draft, draft_rel, data, hashlib.sha256(data).hexdigest()


def _blocks(body):
    """Convert the manuscript Markdown body into WordPress block markup."""
    result = []
    for block in [part.strip() for part in body.replace('\r\n', '\n').split('\n\n') if part.strip()]:
        lines = [line.rstrip() for line in block.split('\n') if line.strip()]
        if not lines:
            continue
        # The editor has separate title/excerpt fields; do not duplicate them.
        lines = [line for line in lines
                 if not line.startswith('# ') and not line.startswith('> ')]
        if not lines:
            continue
        if all(line.startswith('- ') for line in lines):
            items = ''.join(f'<li>{html.escape(line[2:].strip())}</li>' for line in lines)
            result.append(f'<!-- wp:list --><ul>{items}</ul><!-- /wp:list -->')
            continue
        heading = lines[0].lstrip('#').strip()
        if lines[0].startswith('### '):
            result.append(f'<!-- wp:heading {{"level":3}} --><h3>{html.escape(heading)}</h3>'
                          '<!-- /wp:heading -->')
        elif lines[0].startswith('## '):
            result.append(f'<!-- wp:heading --><h2>{html.escape(heading)}</h2>'
                          '<!-- /wp:heading -->')
        else:
            text = ' '.join(lines)
            result.append(f'<!-- wp:paragraph --><p>{html.escape(text)}</p>'
                          '<!-- /wp:paragraph -->')
    return ''.join(result)


def _action(project_id, task_id, draft_rel, draft_sha, editor_url, draft, *, config=None):
    origin = (config or {}).get('origin') or '{0.scheme}://{0.netloc}'.format(urlsplit(editor_url))
    body = draft['body']
    action = {'kind': 'blog_publish', 'project_id': project_id, 'task_id': task_id,
              'draft': draft_rel, 'draft_sha256': draft_sha, 'editor': editor_url,
              'editor_origin': origin, 'platform': draft.get('platform'),
              'manuscript_sha256': draft.get('manuscript_sha256'),
              'qa_review_id': draft.get('qa_review_id'),
              'qa_sha256': draft.get('qa_sha256'),
              'title_sha256': hashlib.sha256(draft['title'].encode('utf-8')).hexdigest(),
              'content_sha256': hashlib.sha256(_blocks(body).encode('utf-8')).hexdigest(),
              'body_fragments': [hashlib.sha256(fragment[:60].encode('utf-8')).hexdigest()
                                 for fragment in _body_fragments(body)]}
    return action


def _fill_action(action):
    value = dict(action)
    value['kind'] = 'blog_editor_fill'
    return value


def _require_approval(store, approval_id, task_id, action, *, min_ttl):
    if not isinstance(approval_id, str) or not approval_id:
        raise Blocked('사람 승인 ID가 필요합니다')
    row = store.db.execute('SELECT * FROM approvals WHERE id=? AND used=0',
                           (approval_id,)).fetchone()
    if (not row or row['task'] != task_id or row['hash'] != digest(action)
            or row['expires'] <= time.time()):
        raise Blocked('이 초안/작업에 대한 유효한 사람 승인이 없습니다')
    if row['expires'] - time.time() < min_ttl:
        raise Blocked('승인 유효기간이 편집기 실행 시간보다 짧습니다: 사람이 다시 승인하세요')
    return row


def _run_driver(store, draft, action, config, *, publish=False, mode=None,
                progress_path=None, stop_file=None, deadline_ms=None,
                expect=None, fill_deadline_ms=None):
    node = _node()
    chrome = _chrome(config.get('chrome'))
    driver = Path(__file__).with_name('devtools_assets') / 'editor-browser.mjs'
    if not driver.is_file():
        raise Blocked('편집기 드라이버 파일이 없습니다')
    content_html = _blocks(draft['body'])
    payload = {'action': mode or ('publish' if publish else 'fill'), 'title': draft['title'],
               'excerpt': draft.get('meta_description', ''),
               'content_html': content_html,
               'content_sha256': hashlib.sha256(content_html.encode('utf-8')).hexdigest()}
    # A dedicated persistent profile is isolated from the user's normal Chrome
    # profile (no cookies, saved passwords, or sessions are imported).
    profile_dir = store.root / 'chrome-profile'
    if profile_dir.is_symlink() or profile_dir.is_junction():
        raise Blocked('NEXUS 브라우저 프로필 링크는 허용하지 않습니다')
    profile_dir.mkdir(mode=0o700, exist_ok=True)
    expect = expect or {}
    with tempfile.TemporaryDirectory(prefix='nexus-editor-', dir=store.root) as temp:
        staging = Path(temp)
        config_path = staging / 'editor.json'
        draft_path = staging / 'draft.json'
        progress = Path(progress_path) if progress_path else (staging / 'progress.json')
        config_path.write_text(json.dumps({
            'url': config['url'], 'headless': config['headless'],
            'timeout_ms': config['timeout_ms'], 'chrome': chrome,
            'profile_dir': str(profile_dir),
            'profile_lock': str(store.root / 'browser.lock'),
            'progress_path': str(progress),
            'stop_file': str(stop_file or (store.root / 'STOP')),
            'publish_deadline_ms': deadline_ms,
            'fill_deadline_ms': fill_deadline_ms,
            'expected_origin': expect.get('origin'),
            'expected_site_url': expect.get('site_url'),
            'expected_user': expect.get('user'),
            'expected_post_id': expect.get('post_id'),
            'expected_hosts': expect.get('hosts')}, ensure_ascii=False),
            encoding='utf-8')
        draft_path.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        try:
            # One NEXUS-driven Chrome per state directory. The OS lock is
            # released on process exit, and a live Chrome is never killed.
            # STOP must terminate this browser child tree immediately, not only
            # at the next Python checkpoint.
            from . import cancel
            with store.lock('browser.lock'):
                process = cancel.run(
                    store.root, [node, str(driver), str(config_path), str(draft_path)],
                    cwd=staging, env=_driver_environment(), timeout=(
                        config['timeout_ms'] / 1000) + 60,
                    label='브라우저 편집기', check_stop=store.check_stop)
        except TimeoutError as exc:
            observed = _read_progress(progress)
            observed.update({'ok': False, 'stages': [],
                             'error': '실제 편집기 제어 시간 초과'})
            raise EditorDriverError('실제 편집기 제어 시간 초과', observed) from exc
        except OSError as exc:
            raise EditorDriverError('실제 편집기 프로세스를 시작할 수 없습니다: ' +
                                    type(exc).__name__, _read_progress(progress)) from exc
    stdout = process.stdout or ''
    stderr = process.stderr or ''
    lines = [line[len('NEXUS_EDITOR_RESULT '):] for line in stdout.splitlines()
             if line.startswith('NEXUS_EDITOR_RESULT ')]
    observed = None
    if len(lines) == 1:
        try:
            value = json.loads(lines[0])
            observed = value if isinstance(value, dict) else None
        except ValueError:
            observed = None
    if observed is None:
        observed = _read_progress(progress)
        observed.update({'ok': False, 'error': '실제 편집기 결과 형식이 올바르지 않습니다'})
        raise EditorDriverError('실제 편집기 결과 형식이 올바르지 않습니다: ' +
                                (stderr or stdout)[:800], observed)
    if isinstance(observed, dict) and 'stages' not in observed:
        observed['stages'] = [line[len('NEXUS_EDITOR_STAGE '):] for line in stderr.splitlines()
                              if line.startswith('NEXUS_EDITOR_STAGE ')]
    if process.returncode != 0 or observed.get('ok') is not True:
        raise EditorDriverError('실제 편집기 제어 실패: ' +
                                str(observed.get('error') or stderr)[:1200], observed)
    return observed


def _read_progress(path):
    try:
        value = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _save_screenshot(store, data, label):
    if not isinstance(data, str) or len(data) < 100:
        raise Blocked('편집기 스크린샷 증거가 없습니다: ' + label)
    try:
        png = base64.b64decode(data, validate=True)
    except (ValueError, TypeError) as exc:
        raise Blocked('편집기 스크린샷 데이터 오류') from exc
    if not 100 <= len(png) <= MAX_SCREENSHOT_BYTES:
        raise Blocked('편집기 스크린샷 크기가 올바르지 않습니다')
    sha = hashlib.sha256(png).hexdigest()
    directory = store.root / 'artifacts'
    if directory.is_symlink() or directory.is_junction():
        raise Blocked('Artifact directory links are forbidden')
    directory.mkdir(exist_ok=True)
    target = directory / (sha + '.png')
    if target.is_symlink() or (target.exists() and target.stat().st_nlink > 1):
        raise Blocked('Artifact links are forbidden')
    _write_atomic(target, png)
    return {'path': str(target), 'sha256': sha, 'bytes': len(png), 'label': label}


def _origin_allowed(expected, actual):
    """WordPress Playground redirects its editor frame to a scoped sandbox host."""
    if expected == 'https://' + PLAYGROUND_HOST:
        return actual in ('https://' + PLAYGROUND_HOST,
                          'https://wpsandbox.wordpress.net')
    return actual == expected


def _stages(observed):
    value = observed.get('stages') if isinstance(observed, dict) else None
    return [str(item) for item in value] if isinstance(value, list) else []


def _typing_started(observed):
    """True when the driver may already have typed (and autosaved) content."""
    if isinstance(observed.get('filled'), dict):
        return True
    return any(stage in ('typing', 'typed', 'filled', 'publish-panel-open',
                         'publish-clicked') for stage in _stages(observed))


def _publish_may_have_happened(observed):
    if observed.get('publish_clicked') is True:
        return True
    return any(stage in ('publish-panel-open', 'publish-clicked')
               for stage in _stages(observed))


def _normalized_text(value):
    return re.sub(r'[^0-9a-z가-힣]+', '', html.unescape(str(value or '')).casefold())


def _body_fragments(body, minimum=40):
    """Return long paragraphs that a published front page must contain."""
    text = re.sub(r'^\s*#{1,6}\s*', '', body or '', flags=re.M)
    rows = []
    for part in re.split(r'\n\s*\n', text):
        cleaned = _normalized_text(part)
        if len(cleaned) >= minimum:
            rows.append(cleaned)
    rows.sort(key=len, reverse=True)
    return rows[:2]


def _body_seen(front_text, body):
    """Verify the server-rendered body, not just the title."""
    text = _normalized_text(front_text)
    if not text:
        return False
    fragments = _body_fragments(body)
    if not fragments:
        return False
    return any(fragment[:min(len(fragment), 60)] in text for fragment in fragments)


def _verify_fill(observed, action, draft, *, publish=False, config=None):
    failures = []
    actual = observed.get('editor_url')
    actual_origin = observed.get('editor_origin')
    if not isinstance(actual, str) or not actual.startswith('https://'):
        failures.append('실제 편집기 주소를 확인하지 못했습니다')
    if not _origin_allowed(action['editor_origin'], actual_origin):
        failures.append('실제 접속 origin 불일치')
    if isinstance(actual, str) and urlsplit(actual).scheme != 'https':
        failures.append('편집기 접속이 https가 아닙니다')
    site = observed.get('site') if isinstance(observed.get('site'), dict) else {}
    user = observed.get('user') if isinstance(observed.get('user'), dict) else {}
    if not isinstance(site.get('url'), str) or not site['url'].startswith('https://'):
        failures.append('실제 편집기 사이트 식별자를 확인하지 못했습니다')
    if user.get('id') is None or not (user.get('name') or user.get('slug')):
        failures.append('실제 편집기 계정 식별자를 확인하지 못했습니다')
    if config:
        expected_site = config.get('expected_site_url')
        if expected_site and '{0.scheme}://{0.netloc}'.format(
                urlsplit(str(site.get('url')))) != '{0.scheme}://{0.netloc}'.format(
                    urlsplit(expected_site)):
            failures.append('설정과 다른 WordPress 사이트에 접속했습니다')
        expected_user = config.get('expected_user')
        names = {str(user.get('name') or ''), str(user.get('slug') or ''),
                 str(user.get('id') or '')}
        if expected_user and expected_user not in names:
            failures.append('승인된 WordPress 계정과 다른 계정입니다')
    if observed.get('content_sha256') != action['content_sha256']:
        failures.append('편집기 본문 해시 불일치')
    filled = observed.get('filled') if isinstance(observed.get('filled'), dict) else {}
    if filled.get('title') != draft['title']:
        failures.append('편집기 제목 재확인 불일치')
    if filled.get('content') is None or hashlib.sha256(
            str(filled.get('content')).encode('utf-8')).hexdigest() != action['content_sha256']:
        failures.append('편집기 본문 재확인 불일치')
    if not isinstance(filled.get('blocks'), int) or filled['blocks'] < 1:
        failures.append('편집기에 블록이 생성되지 않았습니다')
    if not publish and observed.get('publish_clicked') is not False:
        failures.append('승인 전 게시 버튼이 클릭되었습니다')
    if failures:
        raise Blocked('실제 편집기 입력 검증 반려: ' + '; '.join(failures))


def _title_key(value):
    text = re.sub(r'<[^>]+>', ' ', html.unescape(str(value or '')))
    return re.sub(r'[^0-9a-z가-힣]+', '', text.casefold())


def _publish_allowed(config):
    host = (urlsplit(config['url']).hostname or '').lower()
    return host == PLAYGROUND_HOST or config.get('publish_enabled') is True


def _external(config):
    return config['origin'].rstrip('/') != 'https://' + PLAYGROUND_HOST


def _setup(store, project_id, task_id, workspace_root, draft_path, agent_id):
    ensure_schema(store)
    store.check_stop()
    agent = profile(agent_id)
    if agent['team_id'] != 'T5':
        raise Blocked('T5 내부 테스트 팀 프로필이 아닙니다')
    _check_tool(agent, 'execute')
    if not workspace_root:
        raise Blocked('편집기 제어에는 검증된 작업 폴더가 필요합니다')
    root = _validate_workspace_path(workspace_root)
    if not root or not root.is_dir():
        raise Blocked('유효하지 않은 workspace_root 경로입니다')
    draft, draft_rel, _raw, draft_sha = _read_draft(root, draft_path, project_id, task_id)
    config = _editor_config()
    action = _action(project_id, task_id, draft_rel, draft_sha, config['url'], draft,
                     config=config)
    return root, draft, draft_rel, draft_sha, config, action


def request_fill_access(store, *, project_id, task_id, workspace_root, draft_path,
                        agent_id='T5-2'):
    """Request human approval before writing into an external site's editor."""
    _root, _draft, _rel, _sha, config, action = _setup(
        store, project_id, task_id, workspace_root, draft_path, agent_id)
    if not _external(config):
        raise Blocked('기본 WordPress Playground 입력은 별도 승인이 필요하지 않습니다')
    approval_id = store.request_approval(task_id, _fill_action(action))
    return {'approval_id': approval_id, 'action_hash': digest(_fill_action(action)),
            'editor_origin': config['origin'], 'external': True}


def _expect(action, config, post_id=None):
    return {'origin': action['editor_origin'],
            'site_url': config.get('expected_site_url'),
            'user': config.get('expected_user'), 'post_id': post_id}


def fill_editor(store, *, project_id, task_id, workspace_root, draft_path,
                approval_id=None, agent_id='T5-2'):
    """Fill the real editor and stop before publishing. Returns an approval id.

    Typing into the editor (and its autosave) is an external side effect, so the
    approval is reserved atomically before the browser starts. A crash after
    typing is isolated as UNKNOWN and cannot be retried blindly.
    """
    root, draft, draft_rel, draft_sha, config, action = _setup(
        store, project_id, task_id, workspace_root, draft_path, agent_id)
    external = _external(config)
    min_ttl = (config['timeout_ms'] / 1000) + 45
    fill_action = _fill_action(action)
    deadline_ms = None
    if external:
        if not approval_id:
            raise Blocked('외부 사이트 편집기 입력은 사람 승인이 필요합니다: '
                          'blog-editor-request-fill로 승인 요청 후 approve <ID>를 실행하세요')
        row = _require_approval(store, approval_id, task_id, fill_action, min_ttl=min_ttl)
        deadline_ms = int((row['expires'] - 5) * 1000)
    intent = store.reserve_editor_intent(task_id, fill_action,
                                         approval_id if external else None,
                                         min_ttl=min_ttl if external else 0)
    intent_id = intent['id']
    progress_dir = store.root / 'publish-intents'
    progress_dir.mkdir(exist_ok=True)
    progress_path = progress_dir / (intent_id + '.json')
    store.start_publish_intent(intent_id)
    store.check_stop()
    try:
        observed = _run_driver(store, draft, action, config, publish=False,
                               progress_path=progress_path,
                               expect=_expect(action, config),
                               fill_deadline_ms=deadline_ms)
    except EditorDriverError as exc:
        observed = exc.observed or {}
        post_id = observed.get('pre_publish_post_id')
        if post_id is not None:
            store.note_intent_target(intent_id, post_id=post_id)
        status = 'UNKNOWN' if _typing_started(observed) else 'FAILED'
        store.fail_publish_intent(intent_id, status=status, error=str(exc))
        if status == 'UNKNOWN':
            raise Blocked('편집기 입력 도중 중단되어 원격 사이트 내용이 바뀌었을 수 있습니다(UNKNOWN). '
                          '자동 재입력은 금지됩니다. 사람이 사이트를 확인한 뒤 다시 승인하세요. '
                          f'(intent {intent_id})') from exc
        raise Blocked('편집기 입력이 시작되지 않았거나 내용 입력 전에 실패했습니다: '
                      + str(exc)[:800]) from exc
    except Blocked as exc:
        current = store.publish_intent(intent_id)
        if current['status'] == 'EXECUTING':
            store.fail_publish_intent(intent_id, status='UNKNOWN', error=str(exc))
            raise Blocked('편집기 입력 중 중단되어 결과가 불명확합니다(UNKNOWN). 자동 재입력 금지: '
                          f'intent {intent_id}') from exc
        raise
    if observed.get('pre_publish_post_id') is not None:
        store.note_intent_target(intent_id, post_id=observed['pre_publish_post_id'])
    try:
        _verify_fill(observed, action, draft, config=config)
    except Blocked as exc:
        store.fail_publish_intent(intent_id, status='UNKNOWN', error=str(exc))
        raise Blocked('편집기 입력 후 검증에 실패해 원격 사이트가 변경됐을 수 있습니다(UNKNOWN). '
                      '자동 재입력 금지: ' + str(exc)[:900] + f' (intent {intent_id})') from exc
    screenshots = [_save_screenshot(store, observed['screenshots'].get('filled_base64'),
                                    'editor_filled')]
    evidence = {
        'id': uuid.uuid4().hex, 'kind': 'editor_fill', 'intent_id': intent_id,
        'project_id': project_id, 'task_id': task_id,
        'team': 'T5', 'agent': agent_id, 'draft_path': draft_rel,
        'draft_sha256': draft_sha, 'editor_url': observed.get('editor_url'),
        'editor_origin': observed.get('editor_origin'),
        'site': observed.get('site'), 'user': observed.get('user'),
        'publish_clicked': False, 'publish_requested': False,
        'title_readback': observed['filled']['title'],
        'content_sha256': action['content_sha256'],
        'blocks': observed['filled']['blocks'], 'screenshots': screenshots,
        'status': 'EDITOR_FILLED_NOT_PUBLISHED', 'created_at': time.time(),
        'scope': ('real Chrome + real WordPress block editor in the NEXUS-only profile: draft '
                  'written through the editor data store, read back, screenshot saved; '
                  'Publish was not clicked'),
    }
    store.complete_editor_intent(intent_id, status='FILLED', evidence=evidence)
    approval = store.request_approval(task_id, action)
    evidence.update({'approval_id': approval, 'approval_hash': digest(action)})
    store.event(task_id, 't5_editor_filled', {
        'draft': draft_rel, 'editor': observed.get('editor_url'),
        'editor_origin': observed.get('editor_origin'), 'approval_id': approval,
        'intent': intent_id, 'content_sha256': action['content_sha256'],
        'publish_clicked': False})
    return evidence


def _publish_failures(observed, action, draft, post, config):
    failures = []
    if observed.get('publish_clicked') is not True:
        failures.append('게시 버튼 클릭이 확인되지 않았습니다')
    if post.get('status') != 'publish':
        failures.append('게시 상태가 publish가 아닙니다')
    if not isinstance(post.get('link'), str) or not post['link'].startswith('https://'):
        failures.append('게시된 글 주소가 없습니다')
    if _title_key(post.get('title')) != _title_key(draft['title']):
        failures.append('게시된 글 제목이 초안과 다릅니다')
    pre_id = observed.get('pre_publish_post_id')
    if pre_id is None or post.get('id') != pre_id:
        failures.append('편집기가 입력한 게시물 ID와 게시된 게시물 ID가 다릅니다')
    if post.get('link') and urlsplit(post['link']).scheme != 'https':
        failures.append('게시된 글 주소가 https가 아닙니다')
    return failures


def publish_editor(store, *, project_id, task_id, workspace_root, draft_path, approval_id,
                   agent_id='T5-2'):
    """Publish the exact approved draft once, with a durable intent record."""
    root, draft, draft_rel, draft_sha, config, action = _setup(
        store, project_id, task_id, workspace_root, draft_path, agent_id)
    if not _publish_allowed(config):
        raise Blocked('외부 블로그 게시는 설정에서 publish_enabled=true 로 명시해야 합니다')
    min_ttl = (config['timeout_ms'] / 1000) + 45
    existing = store.db.execute('SELECT * FROM approvals WHERE id=?', (approval_id,)).fetchone()
    if (existing and existing['task'] == task_id
            and existing['hash'] != digest(action)):
        store.invalidate_approvals(task_id, reason='draft/QA/target changed after approval')
        raise Blocked('승인 이후 초안·QA·게시 대상이 변경되어 기존 승인을 무효화했습니다: 다시 승인하세요')
    _require_approval(store, approval_id, task_id, action, min_ttl=min_ttl)
    intent = store.reserve_publish_intent(task_id, action, approval_id, min_ttl=min_ttl)
    intent_id = intent['id']
    progress_dir = store.root / 'publish-intents'
    progress_dir.mkdir(exist_ok=True)
    progress_path = progress_dir / (intent_id + '.json')
    observed = {}
    try:
        # The draft may have changed while the human was approving it.
        _draft_now, _rel_now, _raw_now, sha_now = _read_draft(
            root, draft_path, project_id, task_id)
        if sha_now != action['draft_sha256'] or _rel_now != action['draft']:
            store.fail_publish_intent(intent_id, status='FAILED',
                                      error='approval bound to a different draft')
            store.invalidate_approvals(task_id, reason='draft changed after approval')
            raise Blocked('승인 이후 초안이 변경되어 기존 승인을 무효화했습니다: 다시 검토·승인하세요')
        store.check_stop()
        config_now = _editor_config()
        if (config_now['origin'] != action['editor_origin']
                or config_now['url'] != action['editor']):
            store.fail_publish_intent(intent_id, status='FAILED',
                                      error='editor target changed after approval')
            store.invalidate_approvals(task_id, reason='editor target changed')
            raise Blocked('승인된 편집기 대상이 변경되어 게시를 중단했습니다')
        row = _require_approval(store, approval_id, task_id, action, min_ttl=0)
        store.start_publish_intent(intent_id)
        # Last gate before the external process: STOP and TTL are rechecked here,
        # and the driver rechecks both immediately before clicking Publish.
        store.check_stop()
        deadline_ms = int((row['expires'] - 10) * 1000)
        observed = _run_driver(store, draft, action, config, publish=True,
                               progress_path=progress_path, deadline_ms=deadline_ms,
                               expect=_expect(action, config))
    except EditorDriverError as exc:
        observed = exc.observed or {}
        remote = observed.get('post') if isinstance(observed.get('post'), dict) else {}
        if observed.get('pre_publish_post_id') is not None:
            store.note_intent_target(intent_id, post_id=observed['pre_publish_post_id'],
                                     link=remote.get('link'))
        status = 'UNKNOWN' if _publish_may_have_happened(observed) else 'FAILED'
        store.fail_publish_intent(intent_id, status=status, error=str(exc), remote=remote)
        if status == 'UNKNOWN':
            raise Blocked('게시 결과를 확인하지 못했습니다(UNKNOWN). 자동 재시도는 금지됩니다. '
                          f'blog-editor-recover --intent {intent_id} 로 원격 게시물을 확인하세요') from exc
        raise Blocked('게시 실행이 시작되지 않았거나 클릭 전에 실패했습니다: ' + str(exc)[:800]) from exc
    except Blocked as exc:
        current = store.publish_intent(intent_id)
        if current['status'] == 'PREPARED':
            store.fail_publish_intent(intent_id, status='FAILED', error=str(exc))
        elif current['status'] == 'EXECUTING':
            store.fail_publish_intent(intent_id, status='UNKNOWN', error=str(exc))
            raise Blocked('게시 실행 중 중단되어 결과가 불명확합니다(UNKNOWN). 자동 재시도 금지: '
                          f'blog-editor-recover --intent {intent_id}') from exc
        raise
    post = observed.get('post') if isinstance(observed.get('post'), dict) else {}
    if observed.get('pre_publish_post_id') is not None:
        store.note_intent_target(intent_id, post_id=observed['pre_publish_post_id'],
                                 link=post.get('link'))
    try:
        _verify_fill(observed, action, draft, publish=True, config=config)
        failures = _publish_failures(observed, action, draft, post, config)
        front = observed.get('front') if isinstance(observed.get('front'), dict) else {}
        title_seen = bool(front.get('text') and
                          _title_key(draft['title']) in _title_key(front['text']))
        body_seen = _body_seen(front.get('text'), draft['body'])
        if front.get('text') and not body_seen:
            failures.append('게시된 본문이 승인된 초안과 일치하지 않습니다')
        if not observed.get('screenshots', {}).get('published_base64') and not title_seen:
            failures.append('게시 후 화면 증거를 확보하지 못했습니다')
        if failures:
            raise Blocked('; '.join(failures))
    except Blocked as exc:
        store.fail_publish_intent(intent_id, status='UNKNOWN', error=str(exc),
                                  remote=post)
        raise Blocked('게시 클릭 이후 검증에 실패해 결과가 불명확합니다(UNKNOWN): '
                      + str(exc)[:700] + ' 자동 재시도 금지: '
                      f'blog-editor-recover --intent {intent_id}') from exc
    screenshots = []
    try:
        screenshots.append(_save_screenshot(
            store, observed['screenshots'].get('filled_base64'), 'editor_filled'))
        if observed['screenshots'].get('published_base64'):
            screenshots.append(_save_screenshot(
                store, observed['screenshots']['published_base64'], 'editor_published'))
        if observed['screenshots'].get('front_base64'):
            screenshots.append(_save_screenshot(
                store, observed['screenshots']['front_base64'], 'published_front'))
    except Blocked as exc:
        store.event(task_id, 't5_publish_screenshot_failed', {'error': str(exc)[:400]})
    front = observed.get('front') if isinstance(observed.get('front'), dict) else {}
    title_seen = bool(front.get('text') and
                      _title_key(draft['title']) in _title_key(front['text']))
    evidence = {
        'id': uuid.uuid4().hex, 'kind': 'editor_publish',
        'project_id': project_id, 'task_id': task_id, 'intent_id': intent_id,
        'team': 'T5', 'agent': agent_id, 'draft_path': draft_rel,
        'draft_sha256': draft_sha, 'editor_url': observed.get('editor_url'),
        'editor_origin': observed.get('editor_origin'),
        'site': observed.get('site'), 'user': observed.get('user'),
        'publish_clicked': True, 'approval_id': approval_id,
        'post': {'id': post.get('id'), 'status': post['status'],
                 'link': post['link'], 'title': post['title']},
        'front': {'url': front.get('url'), 'title': front.get('title'),
                  'title_seen': title_seen, 'body_seen': body_seen},
        'screenshots': screenshots, 'status': 'PUBLISHED',
        'created_at': time.time(),
        'scope': ('real Chrome + real WordPress block editor in the NEXUS-only profile: exact '
                  'approved draft published once through the editor Publish UI, read back by '
                  'post ID, status and title'),
    }
    store.complete_publish_intent(
        intent_id, remote={'id': post.get('id'), 'link': post.get('link'),
                           'title': post.get('title')}, evidence=evidence)
    store.event(task_id, 't5_editor_published', {
        'draft': draft_rel, 'editor': observed.get('editor_url'),
        'editor_origin': observed.get('editor_origin'), 'approval_id': approval_id,
        'intent': intent_id, 'post': evidence['post'],
        'screenshots': [s['sha256'] for s in screenshots]})
    return evidence


def _approved_hosts(config, intent):
    hosts = set()
    for value in (config.get('url'), config.get('expected_site_url')):
        if isinstance(value, str) and value:
            host = (urlsplit(value).hostname or '').lower()
            if host:
                hosts.add(host)
    if config.get('origin') == 'https://' + PLAYGROUND_HOST:
        hosts.add('wpsandbox.wordpress.net')
    return hosts


def _approved_action(store, config, intent):
    """Recover the approved action without trusting unapproved URLs."""
    row = store.db.execute('SELECT action FROM approvals WHERE id=?',
                           (intent.get('approval'),)).fetchone()
    if not row:
        return {}
    try:
        value = json.loads(row['action'])
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _verify_remote_post(store, config, intent):
    link = intent.get('remote_link')
    if not isinstance(link, str) or not link.startswith('https://'):
        raise Blocked('원격 게시물 주소가 없어 자동 확인할 수 없습니다')
    hosts = _approved_hosts(config, intent)
    if (urlsplit(link).hostname or '').lower() not in hosts:
        raise Blocked('승인된 사이트가 아닌 주소는 확인할 수 없습니다')
    draft = {'title': intent.get('remote_title') or '', 'excerpt': '', 'body': '',
             'content_html': '', 'content_sha256': ''}
    action = {'kind': 'blog_publish_verify', 'editor_origin': config['origin'],
              'title_sha256': '', 'content_sha256': ''}
    observed = _run_driver(store, draft, action, dict(config, url=link), mode='verify',
                           expect={'origin': config['origin'], 'hosts': sorted(hosts)})
    front = observed.get('front') if isinstance(observed.get('front'), dict) else {}
    text = str(front.get('text') or '')
    final = str(front.get('url') or "")
    if (urlsplit(final).hostname or '').lower() not in hosts:
        raise Blocked('원격 확인이 승인된 사이트를 벗어났습니다(리다이렉트 차단)')
    title_seen = bool(intent.get('remote_title') and
                      _title_key(intent['remote_title']) in _title_key(text))
    post_id = front.get('post_id')
    id_seen = (intent.get('remote_post_id') is not None
               and str(post_id) == str(intent.get('remote_post_id')))
    approved = _approved_action(store, config, intent)
    fragments = approved.get('body_fragments')
    normalized = _normalized_text(text)
    body_seen = bool(isinstance(fragments, list) and fragments) and all(
        fragment in {hashlib.sha256(normalized[i:i + 60].encode('utf-8')).hexdigest()
                     for i in range(max(0, len(normalized) - 59))}
        for fragment in fragments)
    return {'verified': bool(title_seen and id_seen and body_seen),
            'url': link, 'final_url': final, 'title_seen': title_seen,
            'post_id': post_id, 'post_id_seen': id_seen,
            'body_seen': body_seen, 'text_chars': len(text),
            'status': front.get('status')}


def recover_pending(store):
    """Safely resolve intents left by a process that died mid-action."""
    ensure_schema(store)
    store.check_stop()
    return store.recover_pending_intents(store.root / 'publish-intents')


def verify_published_intent(store, intent_id, *, verifier=None):
    """Reconcile an UNKNOWN publish by re-reading the remote post. No retries."""
    ensure_schema(store)
    store.check_stop()
    intent = store.publish_intent(intent_id)
    if intent['status'] != 'UNKNOWN':
        raise Blocked('결과 미확인(UNKNOWN) 상태의 게시 의도만 확인할 수 있습니다')
    config = _editor_config()
    result = (verifier or _verify_remote_post)(store, config, intent)
    if not isinstance(result, dict) or result.get('verified') is not True:
        raise Blocked('원격 게시물을 확인하지 못했습니다. UNKNOWN 상태를 유지하며 자동 재시도하지 않습니다')
    return store.resolve_publish_intent(
        intent_id, published=True, remote={
            'id': intent.get('remote_post_id'), 'link': intent.get('remote_link'),
            'title': intent.get('remote_title')},
        evidence={'verified': True, 'url': result.get('url'),
                  'final_url': result.get('final_url'),
                  'title_seen': result.get('title_seen'),
                  'post_id_seen': result.get('post_id_seen'),
                  'body_seen': result.get('body_seen'),
                  'text_chars': result.get('text_chars'), 'reconciled_at': time.time()})
