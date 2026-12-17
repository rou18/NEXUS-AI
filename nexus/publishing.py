"""NEXUS 2.0: browser pre-publish automation that stops before any real publish.

The draft is written as local files, then a trusted headless-Chromium driver fills
the form, renders the preview, and proves the publish control stayed disabled.
No network, no credentials, and no click on the publish button.
"""
import base64
import hashlib
import html
import json
import os
import re
import tempfile
import time
import uuid
from pathlib import Path

from .business import _text, _validate_workspace_path, _check_tool
from .devtools import BROWSER_RESOURCES, _container
from .organization import ensure_schema, profile
from .state import Blocked

PLATFORM = re.compile(r'[a-z][a-z0-9_-]{1,31}')
SLUG = re.compile(r'post-[0-9a-f]{12}')


def _safe_rel(root, relative):
    relative = str(relative).replace('\\', '/')
    if (not relative or relative.startswith('/') or '..' in relative.split('/')
            or ':' in relative or any(part.startswith('.') for part in relative.split('/'))):
        raise Blocked('안전하지 않은 게시 초안 경로입니다')
    target = (root / relative).resolve()
    if not target.is_relative_to(root):
        raise Blocked('작업 폴더 밖에는 게시 초안을 저장할 수 없습니다')
    return relative, target


def _write_atomic(target, data):
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + '.tmp')
    temp.write_bytes(data)
    os.replace(temp, target)
    return hashlib.sha256(data).hexdigest()


def _preview_html(draft):
    title = html.escape(draft['title'])
    meta = html.escape(draft['meta_description'])
    return f"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} — 게시 초안 미리보기</title>
<style>
body {{ font-family: system-ui, sans-serif; max-width: 900px; margin: 2rem auto; padding: 0 1rem; }}
label {{ display: block; margin: 1rem 0 .25rem; font-weight: 600; }}
input, textarea {{ width: 100%; box-sizing: border-box; padding: .5rem; font: inherit; }}
textarea {{ min-height: 12rem; }}
#preview {{ white-space: pre-wrap; border: 1px solid #ccc; padding: 1rem; min-height: 4rem; }}
#publish-button {{ margin-left: .5rem; }}
.status {{ color: #8a4b00; }}
</style>
</head>
<body data-nexus-draft="{html.escape(draft['status'])}">
<h1>게시 초안 확인</h1>
<p class="status">자동 게시가 아닙니다. 이 화면은 게시 직전 확인 단계이며, 게시 버튼은 승인 전까지 비활성화됩니다.</p>
<p><strong>플랫폼:</strong> <span id="platform">{html.escape(draft['platform'])}</span></p>
<label for="title">제목</label>
<input id="title" name="title" autocomplete="off">
<label for="tags">태그</label>
<input id="tags" name="tags" autocomplete="off">
<label for="body">본문 (Markdown)</label>
<textarea id="body" name="body"></textarea>
<div>
<button id="preview-button" type="button">미리보기 확인</button>
<button id="publish-button" type="button" disabled aria-disabled="true">게시 (승인 필요)</button>
</div>
<h2>미리보기</h2>
<pre id="preview"></pre>
<script>
window.__nexusPublished = false;
const title = document.querySelector('#title');
const tags = document.querySelector('#tags');
const body = document.querySelector('#body');
const preview = document.querySelector('#preview');
document.querySelector('#preview-button').addEventListener('click', function () {{
  preview.textContent = title.value + '\\n\\n태그: ' + tags.value + '\\n\\n' + body.value;
  preview.setAttribute('data-rendered', 'true');
}});
document.querySelector('#publish-button').addEventListener('click', function () {{
  window.__nexusPublished = true;
}});
</script>
</body>
</html>
"""


def write_publish_draft(store, *, project_id, task_id, workspace_root, manuscript,
                        platform='blog', agent_id='T3-4', qa_review=None):
    """T3 게시 초안 작성: 실제 게시 없이 로컬 초안 JSON과 브라우저 미리보기 HTML을 만든다."""
    ensure_schema(store)
    store.check_stop()
    agent = profile(agent_id)
    if agent['team_id'] != 'T3':
        raise Blocked('T3 블로그 팀 프로필이 아닙니다')
    _check_tool(agent, 'publish_draft')
    if not isinstance(platform, str) or not PLATFORM.fullmatch(platform):
        raise Blocked('지원하지 않는 게시 플랫폼 이름입니다')
    if not isinstance(manuscript, dict) or manuscript.get('status') != 'MANUSCRIPT_READY':
        raise Blocked('게시 초안에는 검수 준비된 원고가 필요합니다')
    slug = manuscript.get('slug')
    if not isinstance(slug, str) or not SLUG.fullmatch(slug):
        raise Blocked('원고 식별자가 올바르지 않습니다')
    if not workspace_root:
        raise Blocked('게시 초안 작성에는 검증된 작업 폴더(workspace_root)가 필요합니다')
    root = _validate_workspace_path(workspace_root)
    if not root or not root.is_dir():
        raise Blocked('유효하지 않은 workspace_root 경로입니다')

    keyword = manuscript.get('keyword') or ''
    draft = {
        'id': uuid.uuid4().hex, 'project_id': project_id, 'task_id': task_id,
        'team': 'T3', 'agent': agent_id, 'platform': platform, 'slug': slug,
        'title': manuscript['title'], 'meta_description': manuscript['meta_description'],
        'body': manuscript['body'],
        'tags': [keyword, '자료조사', '출처', '가이드'][:4],
        'manuscript_sha256': hashlib.sha256(
            str(manuscript['body']).encode('utf-8')).hexdigest(),
        'status': 'DRAFT_NOT_PUBLISHED', 'requires_human_approval': True,
        'publish_control': 'disabled', 'created_at': time.time(),
    }
    if isinstance(qa_review, dict):
        if not qa_review.get('id') or qa_review.get('passed') is not True:
            raise Blocked('게시 초안에는 실제 통과한 QA 검수 증거가 필요합니다')
        draft['qa_review_id'] = str(qa_review['id'])
        draft['qa_sha256'] = str(qa_review.get('sha256') or '')
        if len(draft['qa_sha256']) != 64:
            raise Blocked('QA 검수 증거 해시가 올바르지 않습니다')
    json_rel, json_target = _safe_rel(root, f'publish/{slug}.json')
    html_rel, html_target = _safe_rel(root, f'publish/{slug}.html')
    json_data = json.dumps(draft, ensure_ascii=False, indent=2).encode('utf-8')
    html_data = _preview_html(draft).encode('utf-8')
    json_sha = _write_atomic(json_target, json_data)
    html_sha = _write_atomic(html_target, html_data)
    store.event(task_id, 't3_publish_draft_prepared', {
        'draft': draft['id'], 'platform': platform, 'json': json_rel,
        'preview': html_rel, 'json_sha256': json_sha, 'preview_sha256': html_sha,
        'status': draft['status'], 'publish_control': 'disabled'})
    return {'draft': draft, 'json_path': json_rel, 'preview_path': html_rel,
            'json_sha256': json_sha, 'preview_sha256': html_sha,
            'status': draft['status'], 'requires_human_approval': True}


def _browser_image():
    profile_path = Path(__file__).resolve().parent.parent / 'config/browser.local.json'
    try:
        image = json.loads(profile_path.read_text(encoding='utf-8'))['image']
    except (OSError, ValueError, KeyError) as exc:
        raise Blocked('Run Setup-Development.cmd first') from exc
    if not isinstance(image, str) or not re.fullmatch(r'sha256:[0-9a-f]{64}', image):
        raise Blocked('Unpinned browser image')
    return image


def browser_preflight(store, *, project_id, task_id, workspace_root, draft_path=None,
                      preview_path=None, agent_id='T5-2'):
    """T5 실제 브라우저 사전 점검: 폼 입력·미리보기 렌더링·게시 버튼 비활성·스크린샷 증거."""
    ensure_schema(store)
    store.check_stop()
    agent = profile(agent_id)
    if agent['team_id'] != 'T5':
        raise Blocked('T5 내부 테스트 팀 프로필이 아닙니다')
    _check_tool(agent, 'execute')
    if not workspace_root:
        raise Blocked('브라우저 사전 점검에는 검증된 작업 폴더가 필요합니다')
    root = _validate_workspace_path(workspace_root)
    if not root or not root.is_dir():
        raise Blocked('유효하지 않은 workspace_root 경로입니다')
    if not draft_path:
        raise Blocked('게시 초안 JSON 경로가 필요합니다')

    draft_rel, draft_target = _safe_rel(root, draft_path)
    if not draft_target.is_file() or draft_target.stat().st_size == 0:
        raise Blocked('게시 초안 JSON 파일이 없습니다: ' + draft_rel)
    try:
        draft = json.loads(draft_target.read_text(encoding='utf-8'))
    except (ValueError, OSError) as exc:
        raise Blocked('게시 초안 JSON을 읽을 수 없습니다') from exc
    required = ('title', 'body', 'tags', 'platform', 'status')
    if not isinstance(draft, dict) or any(key not in draft for key in required):
        raise Blocked('게시 초안 JSON 형식이 올바르지 않습니다')
    if draft['status'] != 'DRAFT_NOT_PUBLISHED':
        raise Blocked('게시 전 확인은 작성된 초안(DRAFT_NOT_PUBLISHED)에만 허용합니다')
    if not isinstance(draft['tags'], list) or not all(isinstance(tag, str) for tag in draft['tags']):
        raise Blocked('게시 초안 태그 형식이 올바르지 않습니다')
    preview_rel = preview_path or f"publish/{draft.get('slug')}.html"
    preview_rel, preview_target = _safe_rel(root, preview_rel)
    if not preview_target.is_file() or preview_target.stat().st_size == 0:
        raise Blocked('브라우저 미리보기 HTML 파일이 없습니다: ' + preview_rel)

    image = _browser_image()
    driver = Path(__file__).with_name('devtools_assets') / 'publish-browser.mjs'
    bootstrap = Path(__file__).with_name('devtools_assets') / 'browser.mjs'
    with tempfile.TemporaryDirectory(prefix='nexus-publish-', dir=store.root) as temp:
        staging = Path(temp)
        project = staging / 'project' / 'publish'
        project.mkdir(parents=True)
        tools = staging / 'tools'
        tools.mkdir()
        (project / Path(preview_rel).name).write_bytes(preview_target.read_bytes())
        (tools / 'draft.json').write_text(json.dumps({
            'title': draft['title'], 'body': draft['body'],
            'tags': draft['tags'], 'platform': draft['platform'],
        }, ensure_ascii=False), encoding='utf-8')
        (tools / 'browser.mjs').write_bytes(bootstrap.read_bytes())
        (tools / 'publish-browser.mjs').write_bytes(driver.read_bytes())
        deadline = time.monotonic() + 60
        page = 'publish/' + Path(preview_rel).name
        result = _container(staging, ['/tools/publish-browser.mjs', page], store, task_id,
                            deadline, image=image, resources=BROWSER_RESOURCES)

    if result['exit_code'] != 0:
        message = (result['stderr'] or result['stdout'])[:1200]
        if message.startswith('NEXUS_BROWSER_UNAVAILABLE '):
            raise Blocked('Browser environment unavailable: ' + message[:500])
        raise Blocked('브라우저 사전 점검 실패: ' + message)
    lines = [line[len('NEXUS_PUBLISH_RESULT '):] for line in result['stdout'].splitlines()
             if line.startswith('NEXUS_PUBLISH_RESULT ')]
    if len(lines) != 1:
        raise Blocked('브라우저 사전 점검 결과 형식이 올바르지 않습니다')
    try:
        observed = json.loads(lines[0])
    except ValueError as exc:
        raise Blocked('브라우저 사전 점검 결과 JSON 오류') from exc
    if not isinstance(observed, dict):
        raise Blocked('브라우저 사전 점검 결과 형식 오류')

    failures = []
    if observed.get('title') != draft['title']:
        failures.append('제목 입력값 불일치')
    expected_body_sha = hashlib.sha256(draft['body'].encode('utf-8')).hexdigest()
    if observed.get('body_sha256') != expected_body_sha:
        failures.append('본문 입력값 불일치')
    if observed.get('tags') != ', '.join(draft['tags']):
        failures.append('태그 입력값 불일치')
    if not isinstance(observed.get('preview_length'), int) or observed['preview_length'] <= 0:
        failures.append('미리보기가 렌더링되지 않았습니다')
    if observed.get('publish_disabled') is not True:
        failures.append('게시 버튼이 활성 상태입니다')
    if observed.get('publish_clicked') is not False:
        failures.append('게시 버튼이 클릭되었습니다')
    screenshot_b64 = observed.get('screenshot_base64')
    if not isinstance(screenshot_b64, str) or len(screenshot_b64) < 100:
        failures.append('스크린샷 증거가 없습니다')
    if failures:
        store.event(task_id, 't5_publish_preflight_rejected', {'reasons': failures})
        raise Blocked('브라우저 사전 점검 반려: ' + '; '.join(failures))

    try:
        screenshot = base64.b64decode(screenshot_b64, validate=True)
    except (ValueError, TypeError) as exc:
        raise Blocked('스크린샷 데이터 오류') from exc
    screenshot_sha = hashlib.sha256(screenshot).hexdigest()
    if observed.get('screenshot_sha256') != screenshot_sha:
        raise Blocked('스크린샷 해시 불일치')
    directory = store.root / 'artifacts'
    if directory.is_symlink() or directory.is_junction():
        raise Blocked('Artifact directory links are forbidden')
    directory.mkdir(exist_ok=True)
    artifact = directory / (screenshot_sha + '.png')
    if artifact.is_symlink() or (artifact.exists() and artifact.stat().st_nlink > 1):
        raise Blocked('Artifact links are forbidden')
    _write_atomic(artifact, screenshot)

    evidence = {
        'id': uuid.uuid4().hex, 'project_id': project_id, 'task_id': task_id,
        'team': 'T5', 'agent': agent_id,
        'draft_id': draft.get('id'), 'platform': draft['platform'],
        'preview_path': preview_rel, 'draft_path': draft_rel,
        'title_sha256': hashlib.sha256(draft['title'].encode()).hexdigest(),
        'body_sha256': expected_body_sha,
        'preview_length': observed['preview_length'],
        'publish_disabled': True, 'publish_clicked': False,
        'screenshot': {'path': str(artifact), 'sha256': screenshot_sha,
                       'bytes': len(screenshot), 'format': 'png'},
        'scope': 'isolated network-disabled Chromium: form fill, preview render, '
                 'screenshot, publish control unclicked; not a live platform publish. '
                 'The container image has no CJK fonts, so Korean text may be blank in the screenshot '
                 'even though the DOM values are hash-verified.',
        'passed': True, 'created_at': time.time(),
    }
    store.event(task_id, 't5_publish_preflight', evidence)
    return evidence
