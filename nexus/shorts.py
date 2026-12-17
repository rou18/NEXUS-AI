"""SPRINT 32: vertical shorts through the already verified AutoClip path.

Reused as-is: the local AutoClip checkout, its faster-whisper transcription,
the NEXUS Ollama endpoint for segment choice, and FFmpeg for the 9:16 render.
No paid provider is called. The source video must be declared as self-produced
or otherwise cleared for use; an unmarked source is refused instead of guessed.
"""
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from . import local_ai
from .production import (_ffprobe, _read, _safe_rel, _sha, _write_json,
                         _write_text)
from .state import Blocked

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_AUTOCLIP = ROOT / '.nexus-temp' / 's30' / 'tools' / 'autoclip'
MIN_SECONDS = 20.0
MAX_SECONDS = 40.0
HANGUL = re.compile(r'[\uac00-\ud7a3]')


def _marker(request, label):
    match = re.search(rf'{label}\s*[:：]\s*([^\n]+)', str(request or ''))
    return match.group(1).strip().strip('"\'`') if match else ''


def _settings():
    autoclip = Path(os.environ.get('NEXUS_AUTOCLIP_ROOT', DEFAULT_AUTOCLIP))
    python = os.environ.get(
        'NEXUS_WHISPER_PYTHON',
        str(ROOT / '.nexus-temp' / 's30r' / 'venv' / 'Scripts' / 'python.exe'))
    return autoclip, Path(python)


def _source(request, root):
    raw = _marker(request, '원본\\s*영상')
    if not raw:
        raise Blocked('원본 영상 경로가 필요합니다 (예: 원본 영상: video/yt-xxx/video.mp4)')
    rights = _marker(request, '사용\\s*권한')
    if rights not in ('자체 제작', '직접 제작', 'CC0', '사용 허용'):
        raise Blocked('사용 권한이 확인된 시험용 영상만 사용할 수 있습니다 '
                      '(예: 사용 권한: 자체 제작)')
    root = Path(root).resolve()
    target = Path(raw)
    target = (root / raw if not target.is_absolute() else target).resolve()
    if target != root and not target.is_relative_to(root):
        raise Blocked('원본 영상은 작업 폴더 안에 있어야 합니다')
    if not target.is_file():
        raise Blocked('원본 영상이 없습니다: ' + raw)
    return target, rights


def _cue_times(raw):
    rows = []
    for block in re.split(r'\r?\n\r?\n+', str(raw).strip()):
        lines = block.splitlines()
        match = re.search(r'(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*'
                          r'(\d{2}):(\d{2}):(\d{2})[,.](\d{3})', '\n'.join(lines))
        if not match:
            continue
        parts = [int(value) for value in match.groups()]
        start = parts[0] * 3600 + parts[1] * 60 + parts[2] + parts[3] / 1000
        end = parts[4] * 3600 + parts[5] * 60 + parts[6] + parts[7] / 1000
        at = next(index for index, line in enumerate(lines) if '-->' in line)
        rows.append({'start': start, 'end': end,
                     'text': ' '.join(lines[at + 1:]).strip()})
    return rows


def _windows(cues):
    found = []
    for first in range(len(cues)):
        for last in range(first, len(cues)):
            start, end = cues[first]['start'], cues[last]['end']
            if end - start < MIN_SECONDS:
                continue
            if end - start > MAX_SECONDS:
                break
            found.append({'start': start, 'end': end, 'cues': cues[first:last + 1]})
    return found


def _choose_window(store, task_id, cues, model='qwen3:8b'):
    """The local model only chooses among real cue-aligned windows."""
    options = _windows(cues)
    if not options:
        raise Blocked('20초 이상 40초 이하의 자막 구간을 만들지 못했습니다')
    listing = '\n\n'.join(
        'W%d [%.1f-%.1f, %.1fs]\n%s' % (
            index, row['start'], row['end'], row['end'] - row['start'],
            '\n'.join(cue['text'] for cue in row['cues']))
        for index, row in enumerate(options[:20], 1))
    prompt = ('아래는 한국어 설명 영상의 음성 인식 자막으로 만든 후보 구간이다.\n'
              '그중 세로형 쇼츠 한 편으로 자기완결적인 구간을 하나 고른다.\n'
              '반드시 후보 ID 하나만 고르고 시작·끝을 바꾸지 않는다.\n'
              '제목은 20자 이내, 훅은 40자 이내.\n'
              'JSON만 출력: {"window": "W1", "title": "...", "hook": "..."}\n\n'
              + listing)
    reply = local_ai.chat_text(
        store, task_id=task_id, model=model, system='JSON만 반환한다.',
        user=prompt + '\n\n반드시 JSON 객체 하나만 반환하세요.',
        max_tokens=400, temperature=0.2, role='shorts_selector')
    try:
        data = json.loads(reply)
    except ValueError as exc:
        raise Blocked('구간 선택 응답이 JSON이 아닙니다') from exc
    match = re.fullmatch(r'W?(\d+)', str(data.get('window', '')).strip())
    if not match or not 1 <= int(match.group(1)) <= len(options[:20]):
        raise Blocked('모델이 유효한 후보 구간을 고르지 못했습니다: %r'
                      % data.get('window'))
    chosen = options[int(match.group(1)) - 1]
    title = str(data.get('title') or '').strip()[:40] or '로컬 AI 쇼츠'
    hook = str(data.get('hook') or '').strip()[:60]
    return {'window': 'W' + match.group(1), 'start': round(chosen['start'], 3),
            'end': round(chosen['end'], 3),
            'duration': round(chosen['end'] - chosen['start'], 3),
            'title': title, 'hook': hook, 'candidate_count': len(options),
            'cues': chosen['cues']}


def _run(command, *, cwd, timeout, label):
    try:
        done = subprocess.run(command, cwd=str(cwd), capture_output=True,
                              text=True, encoding='utf-8', errors='replace',
                              timeout=timeout,
                              env=dict(os.environ, PYTHONIOENCODING='utf-8',
                                       PYTHONUTF8='1'))
    except subprocess.TimeoutExpired as exc:
        raise Blocked(f'{label} 시간 초과 ({timeout}초)') from exc
    if done.returncode != 0:
        raise Blocked(f'{label} 실패 (EXIT {done.returncode}): '
                      + (done.stderr or done.stdout or '')[-600:])
    payload = None
    raw = done.stdout or ''
    start = raw.find('{')
    if start >= 0:
        try:
            payload = json.loads(raw[start:])
        except ValueError:
            payload = None
    if payload is None:
        for line in reversed(raw.splitlines()):
            line = line.strip()
            if line.startswith('{'):
                try:
                    payload = json.loads(line)
                    break
                except ValueError:
                    continue
    if payload is None:
        raise Blocked(label + ' 결과 JSON을 읽지 못했습니다')
    return payload


def run_shorts(store, *, task_id, request, workspace_root, progress=None,
               on_step=None):
    step = on_step or (lambda *args, **kwargs: None)
    root = Path(workspace_root).resolve()
    autoclip, python = _settings()
    folder = root / 'shorts' / task_id
    work = folder / 'work'
    work.mkdir(parents=True, exist_ok=True)

    step('source', 'RUNNING', '사용 권한이 확인된 원본 영상을 검사합니다.')
    source, rights = _source(request, root)
    probe = _ffprobe(source)
    if not probe.get('ok'):
        raise Blocked('원본 영상 스트림을 읽지 못했습니다: ' + str(probe.get('reason')))
    if not autoclip.is_dir() or not python.is_file():
        raise Blocked('검증된 AutoClip 경로 또는 Whisper 실행 환경이 없습니다')
    step('source', 'COMPLETED',
         f"{source.name} · {probe['duration_seconds']}초 · {rights}")

    step('transcribe', 'RUNNING', 'faster-whisper로 한국어 음성을 인식합니다.')
    data = work / 'autoclip-data'
    ingested = _run([str(python), '-m', 'backend.cli', '--data-dir', str(data),
                     'ingest', str(source)], cwd=autoclip, timeout=900,
                    label='AutoClip 음성 인식')
    if not ingested.get('ok') or not ingested.get('project_id'):
        raise Blocked('음성 인식이 완료되지 않았습니다: ' + str(ingested)[:400])
    srt_path = Path(str(ingested.get('srt_path') or ''))
    if not srt_path.is_file():
        raise Blocked('음성 인식 자막 파일이 없습니다')
    cues = _cue_times(srt_path.read_text(encoding='utf-8', errors='replace'))
    korean = [cue for cue in cues if HANGUL.search(cue['text'])]
    if len(cues) < 3 or len(korean) < 3:
        raise Blocked('한국어 자막 구간이 3개 미만입니다 (cue %d)' % len(cues))
    asr_entry = _write_text(root, f'shorts/{task_id}/asr-ko.srt',
                            srt_path.read_text(encoding='utf-8', errors='replace'))
    transcript_entry = _write_json(root, f'shorts/{task_id}/transcript.json', {
        'engine': ingested.get('transcription_engine'), 'cues': cues,
        'korean_cues': len(korean), 'source_seconds': ingested.get('duration_sec')})
    step('transcribe', 'COMPLETED', f'{len(cues)}큐 중 한국어 {len(korean)}큐')

    step('select', 'RUNNING', '로컬 모델이 실제 구간 후보 중 하나를 고릅니다.')
    chosen = _choose_window(store, task_id, cues)
    plan = {'clips': [{
        'id': 'shorts1', 'title': chosen['title'], 'start': chosen['start'],
        'end': chosen['end'], 'hook': chosen['hook'],
        'cover_title': chosen['title'],
        'caption': (chosen['hook'] or chosen['title']) + ' #쇼츠 #로컬AI',
        'tags': ['로컬AI', '쇼츠']}],
        'platforms': ['youtube_shorts'], 'subtitles': True, 'brand_outro': False}
    plan_entry = _write_json(root, f'shorts/{task_id}/plan.json', plan)
    step('select', 'COMPLETED',
         f"{chosen['window']} {chosen['start']}–{chosen['end']}초")

    step('render', 'RUNNING', 'FFmpeg로 9:16 세로 영상을 렌더합니다.')
    rendered = _run([str(python), '-m', 'backend.cli', '--data-dir', str(data),
                     'render', str(ingested['project_id']), '--plan',
                     str(_safe_rel(root, f'shorts/{task_id}/plan.json')),
                     '--platform', 'youtube_shorts'],
                    cwd=autoclip, timeout=900, label='AutoClip 세로 렌더')
    outputs = rendered.get('outputs') or []
    if not outputs:
        raise Blocked('세로 렌더 결과가 없습니다')
    output = outputs[0]
    video_raw = Path(str(output.get('video_path') or ''))
    if not video_raw.is_file():
        raise Blocked('렌더된 세로 영상이 없습니다')
    video_target = folder / 'shorts.mp4'
    shutil.copyfile(video_raw, video_target)
    files = {'shorts.mp4': _sha(video_target)}
    cover_raw = Path(str(output.get('cover_path') or ''))
    if cover_raw.is_file():
        shutil.copyfile(cover_raw, folder / 'cover.jpg')
        files['cover.jpg'] = _sha(folder / 'cover.jpg')
    kit_raw = Path(str(output.get('kit_path') or ''))
    if kit_raw.is_file():
        shutil.copyfile(kit_raw, folder / 'publish-kit.zip')
        files['publish-kit.zip'] = _sha(folder / 'publish-kit.zip')
    step('render', 'COMPLETED', f'{video_target.stat().st_size:,}바이트')

    step('qa', 'RUNNING', '세로 규격·길이·음성·한국어 자막을 독립 측정합니다.')
    measured = _ffprobe(video_target)
    rendered_meta = output.get('render') or {}
    srt_text = _read(_safe_rel(root, f'shorts/{task_id}/asr-ko.srt'))
    hangul_ratio = (len(HANGUL.findall(srt_text)) /
                    max(1, len(re.sub(r'\s+', '', srt_text))))
    items = [
        {'key': 'source_rights', 'ok': rights in ('자체 제작', '직접 제작', 'CC0', '사용 허용'),
         'detail': rights},
        {'key': 'vertical_aspect', 'ok': (measured.get('width'), measured.get('height'))
         == (1080, 1920), 'detail': f"{measured.get('width')}x{measured.get('height')}"},
        {'key': 'duration', 'ok': MIN_SECONDS <= measured.get('duration_seconds', 0) <= MAX_SECONDS,
         'detail': f"{measured.get('duration_seconds')}초"},
        {'key': 'audio_present', 'ok': bool(measured.get('audio_codec')),
         'detail': str(measured.get('audio_codec'))},
        {'key': 'korean_subtitles', 'ok': hangul_ratio >= 0.30 and len(cues) >= 3,
         'detail': f'큐 {len(cues)}개, 한글 비율 {hangul_ratio:.2f}'},
        {'key': 'clip_inside_source',
         'ok': 0 <= chosen['start'] < chosen['end'] <= float(probe['duration_seconds']) + .5,
         'detail': f"{chosen['start']}–{chosen['end']} / {probe['duration_seconds']}"},
    ]
    report = {'schema': 1, 'kind': 'shorts', 'task_id': task_id, 'at': time.time(),
              'passed': all(row['ok'] for row in items), 'items': items,
              'source': source.relative_to(root).as_posix(), 'rights': rights,
              'project_id': ingested['project_id'], 'asr_engine': ingested.get('transcription_engine'),
              'chosen': {key: chosen[key] for key in
                         ('window', 'start', 'end', 'duration', 'title', 'hook')},
              'measured': measured, 'render': {'template': rendered_meta.get('template'),
                                               'llm_calls': rendered.get('llm_calls')}}
    qa_entry = _write_json(root, f'shorts/{task_id}/shorts-qa.json', report)
    store.event(task_id, 'shorts_qa', {
        'passed': report['passed'],
        'failed': [row['key'] for row in items if not row['ok']],
        'duration': measured.get('duration_seconds'), 'qa': qa_entry})
    step('qa', 'COMPLETED' if report['passed'] else 'BLOCKED',
         f"{measured.get('width')}x{measured.get('height')} · "
         f"{measured.get('duration_seconds')}초")
    if not report['passed']:
        raise Blocked('쇼츠 검수 반려: '
                      + ', '.join(row['key'] for row in items if not row['ok']))
    files['asr-ko.srt'] = asr_entry['sha256']
    files['transcript.json'] = transcript_entry['sha256']
    files['plan.json'] = plan_entry['sha256']
    files['shorts-qa.json'] = qa_entry['sha256']
    result_files = {'shorts/' + task_id + '/' + name: value
                    for name, value in files.items()}
    meta = {'kind': 'shorts', 'source': source.as_posix(),
            'video': 'shorts/' + task_id + '/shorts.mp4',
            'subtitles': 'shorts/' + task_id + '/asr-ko.srt',
            'plan': plan_entry, 'qa': qa_entry,
            'chosen': chosen, 'measured': measured,
            'files': result_files}
    return {'meta': meta, 'files': result_files, 'report': report}
