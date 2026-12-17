"""Korean translation of English deliverables with structural QA.

Uses the free local Ollama endpoint only. A translation that drops a code
block, inline command, path, URL or number is reported as a failure instead of
being delivered as if it succeeded.
"""
import hashlib
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_MODEL = os.environ.get('NEXUS_TRANSLATE_MODEL') or 'gemma4:12b'
DEFAULT_ENDPOINT = os.environ.get('NEXUS_TRANSLATE_ENDPOINT') or 'http://127.0.0.1:11434'
MAX_CHUNK = 4500
SYSTEM_PROMPT = (
    '당신은 기술 문서 번역가입니다. 영어 기술 문서를 자연스러운 한국어로 번역합니다. '
    '코드 블록, 인라인 코드, 명령어, 파일 경로, URL, 숫자, 해시 값은 절대 바꾸지 않습니다. '
    '마크다운 구조(제목, 목록, 표)를 그대로 유지합니다. 설명이나 머리말 없이 번역문만 출력합니다.')

FENCE = re.compile(r'```.*?```', re.S)
INLINE = re.compile(r'`([^`\n]+)`')
NUMBER = re.compile(r'(?<![\w.])\d+(?:\.\d+)?(?![\w.])')
HEADING = re.compile(r'^(#{1,6})\s', re.M)
HANGUL = re.compile(r'[\uac00-\ud7a3]')
LATIN = re.compile(r'[A-Za-z]')


class TranslationError(RuntimeError):
    """Translation could not be produced; the caller must report a failure."""


def hangul_ratio(text):
    letters = len(HANGUL.findall(text or ''))
    latin = len(LATIN.findall(text or ''))
    total = letters + latin
    return letters / total if total else 0.0


def looks_english(text):
    return hangul_ratio(text) < 0.05 and len(LATIN.findall(text or '')) > 40


def _normalise(text):
    return ' '.join(str(text).split())


def _chunks(text, limit=MAX_CHUNK):
    """Split at paragraph boundaries without opening a fence in a new chunk."""
    paragraphs = str(text).split('\n\n')
    chunks, buffer, inside_fence = [], '', False
    for paragraph in paragraphs:
        candidate = f'{buffer}\n\n{paragraph}' if buffer else paragraph
        opens = paragraph.count('```') % 2 == 1
        if len(candidate) > limit and buffer and not inside_fence:
            chunks.append(buffer)
            buffer = paragraph
        else:
            buffer = candidate
        inside_fence = inside_fence ^ opens
    if buffer.strip():
        chunks.append(buffer)
    return chunks or [str(text)]


def _default_chat(prompt, *, model, timeout=240):
    payload = {'model': model, 'stream': False, 'think': False,
               'messages': [{'role': 'system', 'content': SYSTEM_PROMPT},
                            {'role': 'user', 'content': prompt}],
               'options': {'temperature': 0, 'num_ctx': 8192}}
    request = urllib.request.Request(
        DEFAULT_ENDPOINT.rstrip('/') + '/api/chat',
        data=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
        headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = json.loads(response.read().decode('utf-8'))
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise TranslationError('로컬 Ollama 번역 요청 실패: ' + type(exc).__name__) from exc
    content = (body.get('message') or {}).get('content') if isinstance(body, dict) else None
    if not isinstance(content, str) or not content.strip():
        raise TranslationError('로컬 번역 응답이 비어 있습니다')
    return content.strip()


PLACEHOLDER = re.compile(r'⟦[A-Z]+\d+⟧')
URL = re.compile(r'https?://\S+')


def _protect(text):
    """Hide code fences, inline code and URLs behind tokens the model keeps."""
    store = {}

    def keep(match, prefix):
        key = f'⟦{prefix}{len(store)}⟧'
        store[key] = match.group(0)
        return key

    text = FENCE.sub(lambda match: keep(match, 'FENCE'), str(text))
    text = INLINE.sub(lambda match: keep(match, 'INL'), text)
    text = URL.sub(lambda match: keep(match, 'URL'), text)
    return text, store


def _restore(text, store):
    missing = [key for key in store if key not in text]
    for key, value in store.items():
        text = text.replace(key, value)
    return text, missing


def _unwrap_outer(text):
    """A README wrapped in one ```markdown fence still has prose to translate."""
    stripped = str(text).strip('\n')
    lines = stripped.split('\n')
    if len(lines) < 4:
        return text, '', ''
    first, last = lines[0].strip(), lines[-1].strip()
    if not first.startswith('```') or last != '```':
        return text, '', ''
    language = first[3:].strip().lower()
    if language not in ('', 'markdown', 'md'):
        return text, '', ''
    return '\n'.join(lines[1:-1]), lines[0] + '\n', '\n```'


def _body(text):
    inner, _head, _tail = _unwrap_outer(text)
    return inner


def translate_markdown(text, *, model=None, chat=None):
    chat = chat or _default_chat
    model = model or DEFAULT_MODEL
    inner, head, tail = _unwrap_outer(text)
    protected, store = _protect(inner)
    translated = []
    for chunk in _chunks(protected):
        prompt = ('다음 마크다운을 한국어로 번역하세요. 코드 블록·명령어·경로·URL·숫자는 '
                  '그대로 두고, 번역문만 출력하세요. ⟦FENCE0⟧ ⟦INL1⟧ ⟦URL2⟧ 같은 '
                  '자리표시자는 번역하거나 지우지 말고 그대로 유지하세요.\n\n' + chunk)
        translated.append(chat(prompt, model=model))
    joined, missing = _restore('\n\n'.join(translated).strip() + '\n', store)
    if missing:
        raise TranslationError('번역 응답이 코드·URL 자리표시자를 삭제했습니다: '
                               + ', '.join(missing[:3]))
    if head:
        return head + joined.rstrip('\n') + tail + '\n'
    return joined


def qa_translation(source, translation):
    """Structural equivalence checks for commands, code, numbers and headings."""
    issues = []
    source = _body(source)
    translation = _body(translation)
    translated_norm = _normalise(translation)
    for block in FENCE.findall(source):
        if _normalise(block) not in translated_norm:
            issues.append('코드 블록 누락: ' + _normalise(block)[:60])
    for token in sorted(set(INLINE.findall(source))):
        if token not in translation:
            issues.append('인라인 코드 누락: ' + token[:60])
    for number in sorted(set(NUMBER.findall(source))):
        if number not in translation:
            issues.append('수치 누락: ' + number)
    for url in sorted(set(re.findall(r'https?://\S+', source))):
        if url not in translation:
            issues.append('URL 누락: ' + url[:80])
    if len(HEADING.findall(source)) != len(HEADING.findall(translation)):
        issues.append('제목 구조 불일치')
    ratio = hangul_ratio(_body(translation))
    if ratio < 0.15:
        issues.append(f'한국어 비율 부족: {ratio:.2f}')
    return {'ok': not issues, 'issues': issues[:20],
            'checks': {'code_blocks': len(FENCE.findall(source)),
                       'inline_code': len(set(INLINE.findall(source))),
                       'numbers': len(set(NUMBER.findall(source))),
                       'hangul_ratio': round(ratio, 3)}}


def target_name(path):
    path = Path(path)
    if path.suffix.lower() == '.md':
        return path.with_name(path.stem + '.ko.md').name
    return path.with_name(path.stem + '.ko' + path.suffix).name


def translate_document(path, *, model=None, chat=None):
    """Translate one English document (or reuse an unchanged Korean copy)."""
    path = Path(path)
    try:
        source = path.read_text(encoding='utf-8')
    except OSError as exc:
        raise TranslationError('원본을 읽을 수 없습니다: ' + path.name) from exc
    if not looks_english(source):
        return {'source': path.name, 'skipped': True, 'ok': True,
                'reason': '영문 본문이 아니어서 번역하지 않았습니다'}
    source_sha = hashlib.sha256(path.read_bytes()).hexdigest()
    target = path.with_name(target_name(path))
    if target.is_file() and target.stat().st_size > 0 \
            and target.stat().st_mtime >= path.stat().st_mtime:
        # An unchanged source already has a Korean copy: reuse it instead of
        # calling the model again (no repeated work, no changed delivery).
        existing = target.read_text(encoding='utf-8')
        reused_qa = qa_translation(source, existing)
        if reused_qa['ok']:
            return {'source': path.name, 'target': target.name,
                    'target_path': str(target.resolve()),
                    'source_sha256': source_sha,
                    'target_sha256': hashlib.sha256(target.read_bytes()).hexdigest(),
                    'ok': True, 'qa': reused_qa, 'reused': True,
                    'model': 'existing'}
    translated = translate_markdown(source, model=model or DEFAULT_MODEL, chat=chat)
    qa = qa_translation(source, translated)
    if not qa['ok']:
        raise TranslationError('번역 구조 검증 실패: ' + '; '.join(qa['issues'][:3]))
    again = hashlib.sha256(path.read_bytes()).hexdigest()
    if again != source_sha:
        raise TranslationError('번역 중 원본이 변경되었습니다')
    target = path.with_name(target_name(path))
    target.write_text(translated, encoding='utf-8')

    return {'source': path.name, 'target': target.name,
            'target_path': str(target.resolve()),
            'source_sha256': source_sha,
            'target_sha256': hashlib.sha256(target.read_bytes()).hexdigest(),
            'ok': True, 'qa': qa, 'model': model or DEFAULT_MODEL}


ERROR_NOTES = {
    'BLOCKED': '차단됨: 사람이 원인을 확인해야 합니다',
    'FAILED': '실패: 실행이 완료되지 않았습니다',
    'REVIEW_REQUIRED': '검수 필요: QA 검토 단계입니다',
    'APPROVAL_REQUIRED': '사람 승인이 필요합니다',
    'RUNNING': '실행 중입니다',
    'QUEUED': '대기열에 있습니다',
    'workforce_run_interrupted': '직원 실행이 중단되었습니다',
    'publish_intent_failed': '게시 시도가 실패했습니다',
}


def error_note(text):
    """Korean explanation for a stored English code/phrase, if one is known."""
    value = str(text or '').strip()
    for code, note in ERROR_NOTES.items():
        if value == code or code in value:
            return note
    return ''
