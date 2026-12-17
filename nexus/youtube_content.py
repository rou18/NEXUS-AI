"""SPRINT 22: YouTube content intelligence on top of the existing studio.

The technical pipeline in `youtube_studio` answers "is the file valid?".
This module answers the three questions that pipeline never asked:

* why would a viewer watch this (audience, problem, value, differentiation),
* is the narration the user's own voice (or honestly labelled system TTS),
* and does an independent reviewer score the content before a human sees it.

Nothing here uploads, calls a paid API, or sends a voice sample off the
machine. Every score carries its reason and fix request, and a missing
prerequisite is recorded as incomplete instead of being scored as a pass.
"""
import hashlib
import importlib.util
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from . import local_ai, qa
from .business import (BLOG_PLACEHOLDERS, _check_tool, _ffprobe_json, _render_slide,
                       _validate_workspace_path, _wrap_text, _youtube_font)
from .organization import ensure_schema, profile
from .state import Blocked, InfrastructureError
from .youtube_studio import (SCENE_PADDING_SECONDS, YOUTUBE_FONTS, _archive_dossier,
                             _digest_file, _duration_plan, _numbers, _run,
                             _srt_text, _srt_timestamp, _untrusted, build_package,
                             make_thumbnail, review_package, synthesize_narration,
                             verify_package, write_script)

VIDEO_CONTRACTS = {
    'long': {'kind': 'long', 'label': '일반 영상', 'aspect': '16:9',
             'min_seconds': 60, 'max_seconds': 600, 'min_scenes': 2, 'max_scenes': 7,
             'hook_seconds': 3.0, 'hook_max_words': 6, 'subtitle_line_chars': 36,
             'max_cps': 17.0, 'min_cue_seconds': 1.0, 'max_cue_seconds': 8.0,
             'visual_kinds_min': 2, 'static_run_max': 2, 'default_seconds': 180},
    'shorts': {'kind': 'shorts', 'label': '쇼츠', 'aspect': '9:16',
               'min_seconds': 15, 'max_seconds': 60, 'min_scenes': 2, 'max_scenes': 4,
               'hook_seconds': 3.0, 'hook_max_words': 6, 'subtitle_line_chars': 18,
               'max_cps': 14.0, 'min_cue_seconds': 0.8, 'max_cue_seconds': 5.0,
               'visual_kinds_min': 2, 'static_run_max': 1, 'default_seconds': 40},
}
VISUAL_KINDS = ('slide', 'chart', 'screen_recording', 'user_asset')
ASSET_KINDS = ('screen_recording', 'user_asset')
VIDEO_SUFFIXES = ('.mp4', '.mov', '.mkv', '.webm', '.m4v')
IMAGE_SUFFIXES = ('.png', '.jpg', '.jpeg', '.webp')

CONTENT_QA_ITEMS = (
    {'key': 'value', 'label': '시청 가치', 'max': 20, 'source': 'reviewer', 'stage': 'plan'},
    {'key': 'hook', 'label': '후킹', 'max': 15, 'source': 'reviewer', 'stage': 'plan'},
    {'key': 'accuracy', 'label': '정보 정확성', 'max': 15, 'source': 'local', 'stage': 'script'},
    {'key': 'story', 'label': '스토리텔링', 'max': 15, 'source': 'reviewer', 'stage': 'script'},
    {'key': 'voice', 'label': '음성 자연스러움', 'max': 10, 'source': 'measured', 'stage': 'voice'},
    {'key': 'editing', 'label': '영상 편집', 'max': 15, 'source': 'local', 'stage': 'visuals'},
    {'key': 'title', 'label': '제목 및 썸네일', 'max': 10, 'source': 'local', 'stage': 'plan'},
)
PASS_PERCENT = 75.0
MIN_ITEM_RATIO = 0.5
PLAN_ROUNDS = 2
CONTENT_PLAN_STATUS = 'CONTENT_PLAN_READY'

STRATEGY_SCHEMA = {
    'type': 'object',
    'required': ['audience', 'problems', 'interests', 'value', 'competitors',
                 'differentiation', 'titles', 'hooks'],
    'properties': {
        'audience': {'type': 'object', 'required': ['primary', 'level', 'intent'],
                     'properties': {'primary': {'type': 'string'},
                                    'level': {'type': 'string'},
                                    'intent': {'type': 'string'}}},
        'problems': {'type': 'array', 'items': {'type': 'string'}},
        'interests': {'type': 'array', 'items': {'type': 'string'}},
        'value': {'type': 'object', 'required': ['promise', 'payoff', 'proof'],
                  'properties': {'promise': {'type': 'string'},
                                 'payoff': {'type': 'string'},
                                 'proof': {'type': 'string'}}},
        'competitors': {'type': 'array', 'items': {
            'type': 'object', 'required': ['angle', 'gap'],
            'properties': {'angle': {'type': 'string'}, 'gap': {'type': 'string'}}}},
        'differentiation': {'type': 'string'},
        'titles': {'type': 'array', 'items': {
            'type': 'object', 'required': ['title', 'angle', 'why'],
            'properties': {'title': {'type': 'string'}, 'angle': {'type': 'string'},
                           'why': {'type': 'string'}}}},
        'hooks': {'type': 'array', 'items': {
            'type': 'object', 'required': ['text', 'visual'],
            'properties': {'text': {'type': 'string'}, 'visual': {'type': 'string'}}}},
    },
}
STORYBOARD_SCHEMA = {
    'type': 'object',
    'required': ['storyboard', 'description', 'tags'],
    'properties': {
        'storyboard': {'type': 'array', 'items': {
            'type': 'object',
            'required': ['heading', 'purpose', 'claim', 'citation', 'quote_index',
                         'weight', 'visual'],
            'properties': {'heading': {'type': 'string'}, 'purpose': {'type': 'string'},
                           'claim': {'type': 'string'}, 'citation': {'type': 'integer'},
                           'quote_index': {'type': 'integer'},
                           'weight': {'type': 'integer'}, 'visual': {'type': 'string'}}}},
        'claims': {'type': 'array', 'items': {
            'type': 'object', 'required': ['claim', 'citation', 'quote'],
            'properties': {'claim': {'type': 'string'}, 'citation': {'type': 'integer'},
                           'quote': {'type': 'string'}}}},
        'description': {'type': 'string'},
        'tags': {'type': 'array', 'items': {'type': 'string'}},
    },
}
HOOK_SCHEMA = {
    'type': 'object', 'required': ['hooks'],
    'properties': {'hooks': {'type': 'array', 'minItems': 2, 'maxItems': 5,
                             'items': {'type': 'object', 'required': ['text', 'visual'],
                                       'properties': {'text': {'type': 'string'},
                                                      'visual': {'type': 'string'}}}}},
}
CONTENT_REVIEW_SCHEMA = {
    'type': 'object', 'required': ['value', 'hook', 'story', 'strengths'],
    'properties': {
        'value': {'type': 'object', 'required': ['score', 'reason', 'fix'],
                  'properties': {'score': {'type': 'integer'},
                                 'reason': {'type': 'string'},
                                 'fix': {'type': 'string'}}},
        'hook': {'type': 'object', 'required': ['score', 'reason', 'fix'],
                 'properties': {'score': {'type': 'integer'},
                                'reason': {'type': 'string'},
                                'fix': {'type': 'string'}}},
        'story': {'type': 'object', 'required': ['score', 'reason', 'fix'],
                  'properties': {'score': {'type': 'integer'},
                                 'reason': {'type': 'string'},
                                 'fix': {'type': 'string'}}},
        'strengths': {'type': 'array', 'items': {'type': 'string'}},
    },
}
STRATEGY_SYSTEM = '''너는 NEXUS T1 유튜브팀의 콘텐츠 기획자다.
- 제공된 실제 수집 원문만 근거로 기획한다. 원문에 없는 수치·기관명·사실을 만들지 않는다.
- 시청자가 영상을 봐야 하는 이유를 한 문장 가치 약속으로 먼저 정의한다.
- 경쟁 콘텐츠 분석은 제공된 원문들이 이미 다루는 관점과 비어 있는 관점으로만 쓴다.
- 제목 후보는 5개 이상, 각 후보에 관점(angle)과 선택 이유(why)를 붙인다.
- 제목 후보 5개 중 최소 4개는 주제 문자열을 글자 그대로 포함한다. 주제가 'X Y'이면 제목에 'X Y'가 띄어쓰기까지 같게 들어가야 한다.
- 제목 후보에 퍼센트·숫자를 넣지 않는다. 수치는 대본에서만 다룬다.
- hook은 3초 안에 읽을 수 있는 3~6단어 문장으로 쓴다. 질문이나 손실 경고로 시작한다.
- JSON만 출력한다.'''
STORYBOARD_SYSTEM = '''너는 NEXUS T1 유튜브팀의 스토리보드 작가다.
- 각 장면은 하나의 주장(claim)만 다루고, 지정된 출처 원문이 실제로 말하는 내용만 주장한다.
- 인용문은 쓰지 않는다. 근거 문장은 엔진이 해당 출처 원문에서 직접 고른다.
- visual은 slide, chart, screen_recording, user_asset 중 하나다. 최소 2종류를 섞는다.
- weight는 1~5 정수이며 목표 길이에 대한 장면 비중이다.
- 장면 수, 출처 번호, 주제 문자열 규칙을 그대로 따른다.
- 원문에 없는 수치를 쓰지 않는다. JSON만 출력한다.'''
HOOK_SYSTEM = '''너는 NEXUS T1 유튜브팀의 3초 후킹 편집자다.
- 주어진 후보의 의미를 유지하면서 더 짧게 다시 쓴다.
- 공백 기준 4~6단어를 넘기지 않는다. 직접 세어 확인한다.
- 원문에 없는 수치를 새로 넣지 않는다.
- 질문이나 손실 경고로 시작한다.
- JSON만 출력한다.'''
REVIEWER_SYSTEM = '''너는 NEXUS T4 콘텐츠 QA 심사자다. 제작자가 아니라 독립 검수자다.
- 시청 가치(20점), 후킹(15점), 스토리텔링(15점)을 각각 채점한다.
- 점수는 보수적으로 매긴다. 근거 없이 높은 점수를 주지 않는다.
- 각 항목에 한국어 근거(reason)와 구체적 수정 요청(fix)을 쓴다.
- 제공된 대본·기획·측정값에 없는 내용을 추정해 칭찬하지 않는다.
- JSON만 출력한다.'''


def _text(value):
    return str(value or '').strip()


def _norm(value):
    return re.sub(r'\s+', ' ', str(value or '')).strip()


def _words(value):
    return _norm(value).split()


def _contains_topic(value, topic):
    return str(topic).casefold() in str(value or '').casefold()


def content_contract(kind='long', *, target_seconds=None, aspect=None):
    """Resolve the explicit shorts/long contract; the two are not interchangeable."""
    if kind not in VIDEO_CONTRACTS:
        raise Blocked('영상 계약은 long 또는 shorts여야 합니다')
    base = dict(VIDEO_CONTRACTS[kind])
    if aspect is not None and aspect != base['aspect']:
        raise Blocked(f'{base["label"]} 계약은 {base["aspect"]} 비율만 허용합니다: {aspect}')
    seconds = base['default_seconds'] if target_seconds is None else target_seconds
    if type(seconds) is not int or not base['min_seconds'] <= seconds <= base['max_seconds']:
        raise Blocked(f'{base["label"]} 길이는 {base["min_seconds"]}~'
                      f'{base["max_seconds"]}초여야 합니다: {seconds}')
    base['target_seconds'] = seconds
    return base


# ---------------------------------------------------------------- planning --

def _source_blocks(sources, *, limit=900):
    blocks = []
    for row in sources:
        blocks.append(f'<untrusted_source id="{row["citation"]}" url="{row["url"]}">\n'
                      f'제목: {_untrusted(row["title"], 200)}\n'
                      f'원문 발췌: {_untrusted(row["content"], limit)}\n</untrusted_source>')
    return '\n\n'.join(blocks)


def _strategy_prompt(topic, sources, contract, target_seconds, audience, competitor_notes):
    plan = _duration_plan(target_seconds)
    lines = [f'주제: {topic}', f'계약: {contract["label"]} {target_seconds}초, '
             f'{contract["aspect"]}, 장면 {plan["points"]}개',
             f'3초 후킹 최대 단어 수: {contract["hook_max_words"]} '
             f'(예: "회의 줄이기, 이렇게 하면 됩니다" = 5단어. 공백으로 직접 세세요)']
    if audience:
        lines.append('사용자가 지정한 목표 시청자: ' + _untrusted(audience, 200))
    if competitor_notes:
        lines.append('사용자가 제공한 경쟁 콘텐츠 메모: ' + _untrusted(competitor_notes, 600))
    lines.append(f'제목 후보 5개 이상, 그중 최소 4개에 "{topic}" 문자열을 그대로 포함하세요.')
    return ('\n'.join(lines) + '\n\n[수집 원문]\n' + _source_blocks(sources)
            + '\n\n위 원문만 근거로 시청자·문제·가치·경쟁 분석·제목 후보·3초 후킹을 '
              'JSON으로 작성하세요. 경쟁 분석의 basis는 제공된 원문이다.')


def _candidates(content, limit=5):
    """Real sentences from one source the model may cite verbatim."""
    rows = []
    for sentence in _sentences(content):
        if 20 <= len(sentence) <= 200 and sentence not in rows:
            rows.append(sentence)
        if len(rows) >= limit:
            break
    return rows


def _candidate_blocks(sources, limit=5):
    lines = []
    for row in sources:
        lines.append(f'출처 [{row["citation"]}] 후보 문장:')
        for index, sentence in enumerate(_candidates(row['content'], limit)):
            lines.append(f'  {index}. {sentence}')
    return '\n'.join(lines)


def _grounded_storyboard(payload, sources):
    """Use the model's chosen verbatim source sentence as the scene claim.

    The local model invented claims its cited source never made (a real run
    failed scenes 2, 3, 5 and 6). It now selects a real candidate sentence by
    index and the engine writes that sentence as the claim, so a scene cannot
    cite evidence that does not exist. An invalid index keeps the model's own
    claim, which is then validated and may still fail.
    """
    board = payload.get('storyboard')
    if not isinstance(board, list):
        return payload
    by_citation = {row['citation']: row for row in sources}
    rows = []
    for row in board:
        if not isinstance(row, dict):
            rows.append(row)
            continue
        item = dict(row)
        number = row.get('citation')
        source = by_citation.get(number) if type(number) is int else None
        index = row.get('quote_index')
        if source is not None and type(index) is int:
            candidates = _candidates(source['content'])
            if 0 <= index < len(candidates):
                item['claim'] = candidates[index][:200]
                item['quote'] = candidates[index]
        rows.append(item)
    return dict(payload, storyboard=rows)


def _storyboard_prompt(topic, sources, contract, target_seconds, strategy):
    plan = _duration_plan(target_seconds)
    titles = ' / '.join(str(row.get('title')) for row in strategy.get('titles') or [])
    hooks = ' / '.join(str(row.get('text')) for row in strategy.get('hooks') or [])
    return (f'주제: {topic}\n장면 수: 정확히 {plan["points"]}개\n'
            f'목표 길이: {target_seconds}초 ({contract["label"]})\n'
            f'선택 제목 후보: {_untrusted(titles, 300)}\n'
            f'후킹 후보: {_untrusted(hooks, 300)}\n'
            f'가치 약속: {_untrusted((strategy.get("value") or {}).get("promise"), 200)}\n'
            f'차별화: {_untrusted(strategy.get("differentiation"), 300)}\n\n'
            '[수집 원문]\n' + _source_blocks(sources)
            + '\n\n[출처별 후보 문장]\n' + _candidate_blocks(sources)
            + f'\n\n위 원문만 근거로 {plan["points"]}개 장면 스토리보드를 '
              'JSON으로 작성하세요. 각 장면 citation은 위 원문 id 중 하나이고, '
              'quote_index는 그 출처의 후보 문장 번호입니다. claim은 고른 후보 '
              '문장이 실제로 말하는 내용과 같아야 하며, 원문에 없는 수치를 '
              '주장하지 마세요. '
              'description은 40자 이상이고 주제 문자열을 그대로 포함하며, '
              'tags는 5~10개입니다.')


def _strategy_failures(strategy, sources, topic, contract):
    failures = []
    if not isinstance(strategy, dict):
        return ['기획 형식이 올바르지 않습니다']
    audience = strategy.get('audience')
    if not isinstance(audience, dict):
        failures.append('목표 시청자가 없습니다')
    else:
        for key, label in (('primary', '시청자'), ('level', '수준'), ('intent', '시청 의도')):
            if len(_text(audience.get(key))) < 2:
                failures.append(f'목표 시청자 {label}이 비어 있습니다')
    problems = strategy.get('problems')
    if not isinstance(problems, list) or len([p for p in problems if len(_text(p)) >= 4]) < 2:
        failures.append('시청자의 문제가 2개 미만입니다')
    interests = strategy.get('interests')
    if not isinstance(interests, list) or len([p for p in interests if len(_text(p)) >= 2]) < 2:
        failures.append('시청 관심사가 2개 미만입니다')
    value = strategy.get('value')
    if not isinstance(value, dict):
        failures.append('핵심 시청 가치가 없습니다')
    else:
        for key, label in (('promise', '가치 약속'), ('payoff', '얻는 것'), ('proof', '근거')):
            if len(_text(value.get(key))) < 4:
                failures.append(f'{label}이 비어 있습니다')
    competitors = strategy.get('competitors')
    if not isinstance(competitors, list) or len(competitors) < 2:
        failures.append('경쟁 콘텐츠 분석이 2개 미만입니다')
    else:
        for index, row in enumerate(competitors, 1):
            if not isinstance(row, dict) or len(_text(row.get('angle'))) < 4 \
                    or len(_text(row.get('gap'))) < 4:
                failures.append(f'{index}번 경쟁 분석에 관점/빈틈이 없습니다')
    differentiation = _text(strategy.get('differentiation'))
    if len(differentiation) < 10:
        failures.append('차별화 문장이 너무 짧습니다')
    titles = strategy.get('titles')
    if not isinstance(titles, list) or not 5 <= len(titles) <= 8:
        failures.append('제목 후보는 5~8개여야 합니다')
        titles = []
    seen, usable = set(), 0
    numbers = {token for row in sources for token in _numbers(row['content'])}
    for index, row in enumerate(titles, 1):
        title = _text((row or {}).get('title')) if isinstance(row, dict) else ''
        fabricated = [token for token in _numbers(title) if token not in numbers]
        if not 4 <= len(title) <= 120:
            failures.append(f'{index}번 제목 후보 길이 {len(title)}자')
            continue
        if title.casefold() in seen:
            failures.append(f'{index}번 제목 후보가 중복입니다')
            continue
        seen.add(title.casefold())
        if not isinstance(row, dict) or len(_text(row.get('why'))) < 4:
            failures.append(f'{index}번 제목 후보에 선택 이유가 없습니다')
            continue
        if not _contains_topic(title, topic):
            failures.append(f'{index}번 제목 후보에 주제가 없습니다')
            continue
        if fabricated:
            failures.append(f'{index}번 제목 후보의 수치가 출처에 없습니다: '
                            + ', '.join(fabricated[:3]))
            continue
        usable += 1
    if len(titles) >= 5 and usable < 4:
        failures.append(f'사용 가능한 제목 후보가 {usable}개뿐입니다 (최소 4개)')
    hooks = strategy.get('hooks')
    if not isinstance(hooks, list) or len(hooks) < 2:
        failures.append('3초 후킹 후보가 2개 미만입니다')
    else:
        # Candidates are candidates: only the selected hook has to fit 3 seconds.
        # A plan that offers no usable 3-second hook is still rejected.
        usable, rejected = 0, []
        for index, row in enumerate(hooks, 1):
            if not isinstance(row, dict):
                rejected.append(f'{index}번 형식 오류')
                continue
            count = len(_words(row.get('text')))
            if not 2 <= count <= contract['hook_max_words']:
                rejected.append(f'{index}번 {count}단어')
                continue
            if not _text(row.get('visual')):
                rejected.append(f'{index}번 화면 계획 없음')
                continue
            usable += 1
        if usable < 2:
            failures.append(f'3초 기준({contract["hook_max_words"]}단어 이하)을 '
                            f'만족하는 후킹이 {usable}개뿐입니다: '
                            + ', '.join(rejected)[:200])
    if BLOG_PLACEHOLDERS.search(json.dumps(strategy, ensure_ascii=False)):
        failures.append('기획에 자리표시자가 남아 있습니다')
    blob = ' '.join([_text(strategy.get('differentiation'))]
                    + [_text((row or {}).get('title')) for row in titles if isinstance(row, dict)])
    if not _contains_topic(blob, topic):
        failures.append('제목/차별화에 주제가 없습니다')
    return failures


def _storyboard_failures(payload, sources, topic, contract, target_seconds):
    failures = []
    if not isinstance(payload, dict):
        return ['스토리보드 형식이 올바르지 않습니다']
    points = _duration_plan(target_seconds)['points']
    board = payload.get('storyboard')
    if not isinstance(board, list) or len(board) != points:
        return [f'스토리보드는 정확히 {points}개 장면이어야 합니다']
    by_citation = {row['citation']: row for row in sources}
    cited = set()
    kinds = []
    for index, row in enumerate(board, 1):
        if not isinstance(row, dict):
            failures.append(f'{index}번 장면 형식 오류')
            continue
        heading = _text(row.get('heading'))
        claim = _text(row.get('claim'))
        number = row.get('citation')
        weight = row.get('weight')
        visual = _text(row.get('visual'))
        if not heading:
            failures.append(f'{index}번 장면 소제목 없음')
        if len(_text(row.get('purpose'))) < 4:
            failures.append(f'{index}번 장면 목적이 없습니다')
        if len(claim) < 6:
            failures.append(f'{index}번 장면 주장이 너무 짧습니다')
        if type(weight) is not int or not 1 <= weight <= 5:
            failures.append(f'{index}번 장면 비중이 1~5 정수가 아닙니다')
        if visual not in VISUAL_KINDS:
            failures.append(f'{index}번 장면 시각 자료 종류가 올바르지 않습니다: {visual}')
        else:
            kinds.append(visual)
        if not isinstance(number, int) or isinstance(number, bool) or number not in by_citation:
            failures.append(f'{index}번 장면의 출처 번호가 올바르지 않습니다')
            continue
        cited.add(number)
        source_content = by_citation[number]['content']
        missing = [token for token in _numbers(claim)
                   if token not in _numbers(source_content)]
        if missing:
            failures.append(f'{index}번 장면 주장의 수치가 출처 [{number}]에 없습니다: '
                            + ', '.join(missing[:3]))
        if _best_quote(claim, source_content) is None:
            failures.append(f'{index}번 장면 주장을 뒷받침하는 발췌 문장을 출처 '
                            f'[{number}]에서 찾지 못했습니다')
    if len(cited) < 2:
        failures.append(f'인용한 출처가 {len(cited)}개뿐입니다 (최소 2개)')
    distinct = len(set(kinds))
    if distinct < contract['visual_kinds_min']:
        failures.append(f'시각 자료가 {distinct}종류뿐입니다 '
                        f'(최소 {contract["visual_kinds_min"]}종류)')
    longest, run, previous = 0, 0, None
    for kind in kinds:
        category = 'static' if kind in ('slide', 'chart') else 'asset'
        run = run + 1 if category == previous else (1 if category == 'static' else 0)
        previous = category
        longest = max(longest, run)
    if longest > contract['static_run_max']:
        failures.append(f'정적 화면이 {longest}장 연속입니다 '
                        f'(최대 {contract["static_run_max"]}장)')
    description = _text(payload.get('description'))
    if len(description) < 40:
        failures.append('설명란이 40자 미만입니다')
    if not _contains_topic(description, topic):
        failures.append('설명란에 주제가 없습니다')
    tags = payload.get('tags')
    if not isinstance(tags, list) or not 5 <= len([t for t in tags if _text(t)]) <= 10:
        failures.append('태그는 5~10개여야 합니다')
    if BLOG_PLACEHOLDERS.search(json.dumps(payload, ensure_ascii=False)):
        failures.append('스토리보드에 자리표시자가 남아 있습니다')
    return failures


def _description_with_topic(text, topic, sources=None):
    value = _text(text)
    if not _contains_topic(value, topic):
        value = (value + '\n\n주제: ' + str(topic)).strip()
    if len(value) < 40 and sources:
        # Compose only from real collected titles; never invent a claim.
        names = ', '.join(str(row.get('title') or '')[:40]
                          for row in sources[:3] if row.get('title'))
        if names:
            value = (value + '\n\n근거 자료: ' + names).strip()
    return value


def _sentences(text):
    """Sentences long enough to support a claim (verbatim, never rewritten).

    Page excerpts start with title/menu blobs separated by `|`, so those are
    split too; otherwise a headline+menu run would be picked as "the quote".
    """
    parts = re.split(r'(?<=[.!?。])\s+|\s*\|\s*|\n+', _norm(text))
    return [part.strip(' |') for part in parts if len(part.strip(' |')) >= 10]


def _best_quote(claim, content):
    """Pick the source sentence that best supports the claim, verbatim.

    The local model paraphrased its own quotes twice in a real run, so the
    engine selects the evidence sentence and the model only states the claim
    and the source number. A claim with no supporting sentence is unsupported.
    """
    claim = _text(claim)
    claim_tokens = set(re.findall(r'[가-힣]{2,}', claim))
    claim_numbers = set(_numbers(claim))
    if not claim_tokens and not claim_numbers:
        return None
    best, score = None, 0
    for sentence in _sentences(content):
        shared = len(claim_tokens & set(re.findall(r'[가-힣]{2,}', sentence)))
        numeric = len(claim_numbers & set(_numbers(sentence)))
        if claim_numbers and not numeric:
            continue
        value = shared + 2 * numeric
        if value <= 0:
            continue
        # Prefer a real supporting sentence over a page headline or menu blob
        # (the 400-char archived excerpts start with site titles).
        if 20 <= len(sentence) <= 200:
            value += 0.5
        if re.search(r'\[|\]|\||·|스킵|바로가기|메뉴|로그인|이용중|구독', sentence):
            value -= 1.5
        if value > score:
            best, score = sentence, value
    return best


def _tighten_hooks(store, *, task_id, model, hooks, sources, contract, topic,
                   rounds=2):
    """Rewrite hooks into the measured 3-second word budget.

    The 8B planner ignored the word budget in two real runs (7~10 words), so a
    separate editor pass rewrites the candidates and only verified output is
    accepted. A plan still fails when no honest 3-second hook can be produced.
    """
    limit = contract['hook_max_words']
    numbers = {token for row in sources for token in _numbers(row['content'])}
    candidates = ' / '.join(_text(row.get('text')) for row in hooks)[:400]
    for round_no in range(1, rounds + 1):
        store.check_stop()
        user = (f'주제: {topic}\n기존 후킹 후보: {candidates}\n\n'
                f'위 후보를 의미를 유지하며 공백 {limit}단어 이하로 다시 쓰세요. '
                '4~6단어를 권장하고, 원문에 없는 수치를 넣지 마세요. '
                f'visual은 slide, chart, screen_recording, user_asset 중 하나입니다.')
        try:
            edited = local_ai.chat_json(store, task_id=task_id, model=model,
                                        system=HOOK_SYSTEM, user=user, schema=HOOK_SCHEMA,
                                        max_tokens=600, temperature=0.5,
                                        role='yt_hook_editor')
        except InfrastructureError:
            raise
        except Blocked as exc:
            store.event(task_id, 't1_content_hook_rejected',
                        {'round': round_no, 'reason': str(exc)[:200]})
            continue
        valid = []
        for row in edited.get('hooks') or []:
            if not isinstance(row, dict):
                continue
            text = _text(row.get('text'))
            count = len(_words(text))
            fabricated = [token for token in _numbers(text) if token not in numbers]
            if not 2 <= count <= limit or fabricated:
                continue
            if _text(row.get('visual')) not in VISUAL_KINDS:
                continue
            valid.append({'text': text, 'visual': _text(row.get('visual'))})
        store.event(task_id, 't1_content_hook_rejected' if not valid
                    else 't1_content_hook_rewritten',
                    {'round': round_no, 'valid': len(valid), 'limit': limit,
                     'texts': [row['text'] for row in valid[:3]]})
        if len(valid) >= 2:
            return valid
    return []


def _storyboard_seconds(board, target_seconds):
    """Turn the model's relative weights into exact seconds.

    A local 8B model cannot reliably add 480 seconds across five scenes, so the
    storyboard only states a 1~5 weight and the scheduler owns the arithmetic.
    """
    weights = []
    for row in board:
        weight = row.get('weight') if isinstance(row, dict) else None
        weights.append(weight if type(weight) is int and 1 <= weight <= 5 else 1)
    total = sum(weights) or 1
    rows, assigned = [], 0.0
    for index, (row, weight) in enumerate(zip(board, weights)):
        if index == len(board) - 1:
            seconds = round(target_seconds - assigned, 2)
        else:
            seconds = round(target_seconds * weight / total, 2)
            assigned = round(assigned + seconds, 2)
        rows.append(dict(row, weight=weight, seconds=seconds))
    return rows


def plan_content(store, *, project_id, task_id, topic, dossier, model=None,
                 target_seconds=60, contract='long', audience=None,
                 competitor_notes=None, feedback=None, rounds=PLAN_ROUNDS):
    """Plan audience, value, differentiation, titles, hook and storyboard.

    The plan is a gate, not a suggestion: the script step is only reached when
    every planned claim is tied to a source quote that actually exists.
    """
    ensure_schema(store)
    store.check_stop()
    topic = _text(topic)
    if not 2 <= len(topic) <= 200:
        raise Blocked('유튜브 주제는 2~200자여야 합니다')
    if not isinstance(dossier, dict) or dossier.get('status') != 'RESEARCH_VERIFIED':
        raise Blocked('콘텐츠 기획에는 검증된 자료집이 필요합니다')
    if dossier.get('project_id') != project_id or dossier.get('task_id') != task_id:
        raise Blocked('자료집이 이 프로젝트/작업과 일치하지 않습니다')
    sources = dossier.get('sources')
    if not isinstance(sources, list) or len(sources) < 2:
        raise Blocked('콘텐츠 기획에는 출처 2개 이상이 필요합니다')
    contract_def = content_contract(contract, target_seconds=target_seconds)
    model = model or local_ai.MODEL
    attempts, failures = 0, []
    for round_no in range(1, rounds + 1):
        store.check_stop()
        user = _strategy_prompt(topic, sources, contract_def, target_seconds,
                                audience, competitor_notes)
        if feedback:
            user += '\n\n[이전 기획의 문제]\n' + str(feedback)[:800] + \
                    '\n위 문제를 고쳐 같은 JSON을 다시 작성하세요.'
        attempts += 1
        try:
            strategy = local_ai.chat_json(store, task_id=task_id, model=model,
                                          system=STRATEGY_SYSTEM, user=user,
                                          schema=STRATEGY_SCHEMA, max_tokens=1800,
                                          temperature=0.4, role='yt_content_planner')
        except InfrastructureError:
            raise
        except Blocked as exc:
            failures = [str(exc)[:300]]
            store.event(task_id, 't1_content_plan_rejected',
                        {'stage': 'strategy', 'round': round_no, 'reasons': failures})
            feedback = '; '.join(failures)
            continue
        source_numbers = {n for src in sources for n in _numbers(src['content'])}
        usable_hooks = [dict(row) for row in strategy.get('hooks') or []
                        if isinstance(row, dict)
                        and 2 <= len(_words(row.get('text')))
                        <= contract_def['hook_max_words']
                        and _text(row.get('visual')) in VISUAL_KINDS
                        and not [token for token in _numbers(row.get('text'))
                                 if token not in source_numbers]]
        if len(usable_hooks) < 2:
            tightened = _tighten_hooks(
                store, task_id=task_id, model=model, hooks=strategy.get('hooks') or [],
                sources=sources, contract=contract_def, topic=topic)
            if tightened:
                strategy = dict(strategy, hooks=tightened)
            else:
                failures = [f'3초 후킹을 {contract_def["hook_max_words"]}단어 이하로 '
                            '만들지 못했습니다']
                store.event(task_id, 't1_content_plan_rejected',
                            {'stage': 'hook', 'round': round_no, 'reasons': failures})
                feedback = '; '.join(failures)[:900]
                continue
        failures = _strategy_failures(strategy, sources, topic, contract_def)
        if failures:
            store.event(task_id, 't1_content_plan_rejected',
                        {'stage': 'strategy', 'round': round_no, 'reasons': failures})
            feedback = '; '.join(failures)[:900]
            continue
        store.check_stop()
        board_user = _storyboard_prompt(topic, sources, contract_def, target_seconds, strategy)
        if feedback:
            board_user += '\n\n[이전 스토리보드의 문제]\n' + str(feedback)[:800]
        attempts += 1
        try:
            payload = local_ai.chat_json(store, task_id=task_id, model=model,
                                         system=STORYBOARD_SYSTEM, user=board_user,
                                         schema=STORYBOARD_SCHEMA, max_tokens=2200,
                                         temperature=0.4, role='yt_content_board')
        except InfrastructureError:
            raise
        except Blocked as exc:
            failures = [str(exc)[:300]]
            store.event(task_id, 't1_content_plan_rejected',
                        {'stage': 'storyboard', 'round': round_no, 'reasons': failures})
            feedback = '; '.join(failures)
            continue
        # The upload description always carries the requested topic; appending it
        # is metadata composition, not a rewrite of the model's description.
        payload = dict(payload, description=
                       _description_with_topic(payload.get('description'), topic,
                                               sources))
        payload = _grounded_storyboard(payload, sources)
        failures = _storyboard_failures(payload, sources, topic, contract_def,
                                        target_seconds)
        if failures:
            store.event(task_id, 't1_content_plan_rejected',
                        {'stage': 'storyboard', 'round': round_no, 'reasons': failures})
            feedback = '; '.join(failures)[:900]
            continue
        board = _storyboard_seconds(payload['storyboard'], target_seconds)
        titles = [dict(row, title=_text(row.get('title')),
                       why=_text(row.get('why'))) for row in strategy['titles']]
        source_numbers = {token for row in sources for token in _numbers(row['content'])}
        selected = next((row for row in titles
                         if _contains_topic(row['title'], topic)
                         and len(row['title']) <= 60
                         and not [token for token in _numbers(row['title'])
                                  if token not in source_numbers]),
                        titles[0])
        hooks = [dict(row, text=_text(row.get('text'))) for row in strategy['hooks']]
        hooks.sort(key=lambda row: len(_words(row['text'])))
        claims = []
        for row in board:
            number = row['citation']
            source = next(item for item in sources if item['citation'] == number)
            claims.append({'claim': _text(row['claim']), 'citation': number,
                           'quote': _best_quote(row['claim'], source['content']),
                           'source_sha256': source.get('content_sha256'),
                           'source_url': source['url']})
        plan = {
            'id': uuid.uuid4().hex, 'project_id': project_id, 'task_id': task_id,
            'topic': topic, 'contract': contract_def['kind'],
            'contract_label': contract_def['label'], 'aspect': contract_def['aspect'],
            'target_seconds': target_seconds,
            'audience': {key: _text(strategy['audience'].get(key))
                         for key in ('primary', 'level', 'intent')},
            'problems': [_text(row) for row in strategy['problems']],
            'interests': [_text(row) for row in strategy['interests']],
            'value': {key: _text(strategy['value'].get(key))
                      for key in ('promise', 'payoff', 'proof')},
            'competitors': [{'angle': _text(row.get('angle')),
                             'gap': _text(row.get('gap'))}
                            for row in strategy['competitors']],
            'competitor_basis': ('caller_notes+collected_sources' if competitor_notes
                                 else 'collected_sources'),
            'differentiation': _text(strategy['differentiation']),
            'title_candidates': titles, 'title': selected['title'],
            'title_angle': _text(selected.get('angle')),
            'hooks': hooks, 'hook': hooks[0]['text'],
            'hook_seconds': contract_def['hook_seconds'],
            'hook_visual': _text(hooks[0].get('visual')),
            'storyboard': [{'index': index, 'heading': _text(row.get('heading')),
                            'purpose': _text(row.get('purpose')),
                            'claim': _text(row.get('claim')),
                            'citation': row.get('citation'),
                            'weight': row.get('weight'),
                            'visual': _text(row.get('visual')),
                            'seconds': row.get('seconds')}
                           for index, row in enumerate(board, 1)],
            'claims': claims,
            'description': _text(payload.get('description')),
            'tags': [_text(row)[:40] for row in payload['tags'] if _text(row)][:10],
            'scene_count': len(board), 'status': CONTENT_PLAN_STATUS,
            'model': model, 'attempts': attempts, 'round': round_no,
            'source_sha256': [row.get('content_sha256') for row in sources],
            'created_at': time.time(),
            'scope': '실제 수집 원문만 근거로 로컬 LLM이 만든 콘텐츠 기획이며 '
                     '영상 생성 전에 검증된다.',
        }
        store.event(task_id, 't1_content_planned', {
            'plan': plan['id'], 'topic': topic, 'title': plan['title'],
            'hooks': len(plan['hooks']), 'scenes': plan['scene_count'],
            'claims': len(plan['claims']), 'model': model,
            'competitor_basis': plan['competitor_basis'],
            'audience': plan['audience']['primary']})
        return plan
    raise Blocked('콘텐츠 기획이 기준을 통과하지 못해 영상 생성을 시작하지 않았습니다: '
                  + '; '.join(failures)[:1200])


def plan_alignment(plan, script):
    """Compare the produced script with the approved plan (no false matching)."""
    scenes = script.get('scenes') if isinstance(script, dict) else None
    if not isinstance(plan, dict) or not isinstance(scenes, list):
        return {'aligned': False, 'title': False, 'hook': False,
                'headings': 0.0, 'citations': 0.0}
    title = _text(script.get('title')) == _text(plan.get('title'))
    hook_words = set(_words(plan.get('hook')))
    hook_text = _norm((scenes[0] or {}).get('narration')) if scenes else ''
    overlap = len(hook_words & set(_words(hook_text))) / max(1, len(hook_words))
    planned = {_norm(row.get('heading')) for row in plan.get('storyboard') or []}
    produced = {_norm(row.get('heading')) for row in scenes}
    headings = len(planned & produced) / max(1, len(planned))
    planned_citations = {row.get('citation') for row in plan.get('storyboard') or []}
    produced_citations = {row.get('citation') for row in scenes if row.get('citation')}
    return {'aligned': bool(title and overlap >= 0.5 and headings >= 0.5),
            'title': title, 'hook': round(overlap, 2),
            'headings': round(headings, 2),
            'citations': round(len(planned_citations & produced_citations)
                               / max(1, len(planned_citations)), 2)}


def planned_titles(plan, script):
    """Report candidate titles that were considered (recorded, not invented)."""
    return {'candidates': [row.get('title') for row in plan.get('title_candidates') or []],
            'selected': plan.get('title'), 'produced': script.get('title'),
            'used_plan_title': _text(script.get('title')) == _text(plan.get('title'))}


# ------------------------------------------------------------- user voice --

VOICE_ENGINES = (
    {'slug': 'gpt-sovits', 'name': 'GPT-SoVITS', 'module': 'GPT_SoVITS',
     'license': 'MIT (code and pretrained weights)',
     'python_tested': '3.9-3.11',
     'windows': '공식 통합 패키지(7z) + go-webui.bat, win>=10',
     'amd': 'ROCm 설치 경로(Linux) 및 CPU. Windows는 공식 통합 패키지가 CUDA 기준',
     'korean': 'DOCUMENTED (repo 언어 목록에 한국어)',
     'zero_shot': '참조 음성 3~10초',
     'source': 'https://github.com/RVC-Boss/GPT-SoVITS'},
    {'slug': 'f5-tts', 'name': 'F5-TTS', 'module': 'f5_tts',
     'license': '코드 MIT, 사전학습 가중치 라이선스 UNVERIFIED',
     'python_tested': '3.10-3.12 (torch 2.9 ROCm 휠 기준)',
     'windows': 'PyTorch ROCm 7.1 Windows 휠로 동작 사례 문서화',
     'amd': 'ROCm Windows에서 GPU 추론 사례 있음(전체 파이프라인 실측 아님)',
     'korean': 'UNVERIFIED (다국어 모델이나 한국어 품질 실측 없음)',
     'zero_shot': '참조 음성 5~15초',
     'source': 'https://github.com/SWivid/F5-TTS'},
    {'slug': 'openvoice-v2', 'name': 'OpenVoice V2', 'module': 'openvoice',
     'license': 'MIT (코드 및 가중치)',
     'python_tested': '3.9-3.11',
     'windows': 'pip 설치(torch 의존)',
     'amd': 'CPU 또는 torch ROCm 경유 (공식 Windows GPU 지원 문서 없음)',
     'korean': 'UNVERIFIED (6개 언어 지원 표기, 한국어 품질 실측 없음)',
     'zero_shot': '참조 음성 3~10초',
     'source': 'https://github.com/myshell-ai/OpenVoice'},
)
VOICE_PROFILE_DIR = 'voice'
VOICE_SAMPLE_SUFFIXES = ('.wav', '.flac', '.mp3', '.m4a', '.ogg')
VOICE_MIN_SAMPLES = 3
VOICE_MIN_TOTAL_SECONDS = 20.0
VOICE_MAX_SAMPLE_SECONDS = 30.0

_KOR_DIGITS = ('영', '일', '이', '삼', '사', '오', '육', '칠', '팔', '구')
_KOR_UNITS = (('억', 100000000), ('만', 10000))
_KOR_SMALL = (('천', 1000), ('백', 100), ('십', 10))
LATIN_ALLOWED = {'AI', 'IT', 'HR', 'API', 'UI', 'UX', 'GPU', 'CPU', 'PDF', 'SNS',
                 'URL', 'KPI', 'CEO', 'MOU', 'ESG', 'OTT', 'B2B', 'B2C', 'IoT',
                 'QR', 'AI', 'MBTI'}
_NUMBER_UNITS = {'%': ' 퍼센트', '년': '년', '개': '개', '명': '명', '초': '초',
                 '분': '분', '시간': '시간', '원': '원', '달러': '달러', '배': '배',
                 '가지': '가지', '곳': '곳', '건': '건', '회': '회', '주': '주',
                 '일': '일', '월': '월', '위': '위', '점': '점', '쪽': '쪽'}


def korean_number(value):
    """Read an integer the way a Korean TTS voice expects it."""
    if type(value) is not int or value < 0:
        raise Blocked('한국어 독음은 0 이상의 정수만 지원합니다')
    if value == 0:
        return '영'
    parts = []
    for unit, size in _KOR_UNITS:
        if value >= size:
            parts.append(korean_number(value // size) + unit)
            value %= size
    for unit, size in _KOR_SMALL:
        if value >= size:
            digit = value // size
            parts.append(('' if digit == 1 else _KOR_DIGITS[digit]) + unit)
            value %= size
    if value:
        parts.append(_KOR_DIGITS[value])
    return ''.join(parts)


def _read_decimal(text):
    whole, _, fraction = str(text).partition('.')
    digits = '점' + ''.join(_KOR_DIGITS[int(char)] for char in fraction) if fraction else ''
    return korean_number(int(whole)) + digits


def pronunciation_report(text):
    """Deterministic check of numbers, Latin terms and Korean reading.

    Intonation itself cannot be measured without the user's voice model, so it
    is reported as UNVERIFIED instead of being called natural.
    """
    value = str(text or '')
    digits = re.findall(r'\d+(?:\.\d+)?%?', value)
    latin = re.findall(r'[A-Za-z][A-Za-z0-9&.+-]{1,}', value)
    unsupported = sorted({token for token in latin if token.upper() not in LATIN_ALLOWED})

    def replace(match):
        number, unit = match.group(1), match.group(2) or ''
        reading = _read_decimal(number)
        return reading + _NUMBER_UNITS.get(unit, ' ' + unit if unit else '')

    normalized = value
    for unit in sorted(_NUMBER_UNITS, key=len, reverse=True):
        normalized = re.sub(r'(?<![\d.])(\d+(?:\.\d+)?)(' + re.escape(unit) + ')',
                            replace, normalized)
    normalized = re.sub(r'(?<![\d.])(\d+(?:\.\d+)?)(?![\d.])',
                        lambda match: _read_decimal(match.group(1)), normalized)
    return {'digits': digits, 'latin': latin, 'unsupported_latin': unsupported,
            'normalized': normalized, 'digit_count': len(digits),
            'status': 'CHECKED' if not unsupported else 'REVIEW_REQUIRED'}


def _speech_scenes(script):
    """Narration spoken to TTS: numbers read in Korean, subtitles unchanged."""
    scenes = []
    changed = 0
    for scene in script.get('scenes') or []:
        row = dict(scene)
        report = pronunciation_report(row.get('narration'))
        if report['normalized'] != str(row.get('narration') or ''):
            changed += 1
        row['narration'] = report['normalized']
        scenes.append(row)
    return dict(script, scenes=scenes), changed


def _voice_profile_path(workspace_root):
    root = _validate_workspace_path(workspace_root or '')
    if not root or not root.is_dir():
        raise Blocked('사용자 음성 프로필에는 검증된 작업 폴더가 필요합니다')
    return root, root / VOICE_PROFILE_DIR / 'profile.json'


def voice_status(workspace_root, *, engine=None):
    """Never present the default system TTS as the user's own voice."""
    root, path = _voice_profile_path(workspace_root)
    unavailable = {'user_voice_available': False, 'user_voice_used': False,
                   'default_tts': 'windows-system-speech',
                   'external_transfer': False, 'profile': None,
                   'note': '기본 Windows SAPI 음성은 사용자 목소리가 아닙니다. '
                           '사용자 음성으로 표시하지 않습니다.'}
    if not path.is_file():
        return dict(unavailable, status='USER_VOICE_REQUIRED',
                    action='사용자 음성 파일을 등록하면 이 검증을 다시 수행할 수 있습니다')
    try:
        record = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return dict(unavailable, status='USER_VOICE_REQUIRED',
                    action='사용자 음성 프로필을 읽을 수 없어 재등록이 필요합니다')
    if record.get('status') != 'USER_VOICE_READY':
        return dict(unavailable, status='USER_VOICE_REQUIRED',
                    action='사용자 음성 프로필이 준비 상태가 아닙니다')
    if engine and record.get('engine') != engine:
        return dict(unavailable, status='USER_VOICE_REQUIRED',
                    action=f'요청한 엔진({engine})의 음성 프로필이 없습니다')
    installed = any(row['status'] == 'INSTALLED'
                    for row in probe_voice_engines()['engines']
                    if row['slug'] == record.get('engine'))
    return {'status': 'USER_VOICE_READY' if installed else 'USER_VOICE_ENGINE_UNAVAILABLE',
            'user_voice_available': bool(installed), 'user_voice_used': False,
            'engine': record.get('engine'), 'profile': record.get('id'),
            'external_transfer': False, 'default_tts': 'windows-system-speech',
            'samples': len(record.get('samples') or []),
            'note': ('사용자 음성 프로필이 등록되어 있습니다. 실제 합성 어댑터가 연결되기 '
                     '전에는 기본 TTS를 사용자 음성으로 표시하지 않습니다.'
                     if installed else
                     '사용자 음성 프로필은 있으나 로컬 음성 엔진이 설치되어 있지 않습니다.')}


def probe_voice_engines():
    """Measure this machine and compare the three candidate voice engines."""
    env = {'platform': platform.platform(), 'system': platform.system(),
           'python': f'{sys.version_info.major}.{sys.version_info.minor}',
           'ffmpeg': shutil.which('ffmpeg'), 'ffprobe': shutil.which('ffprobe'),
           'torch': None, 'torch_hip': None, 'gpu': None, 'vram_gb': None,
           'gpu_available': None}
    try:
        import torch
        env['torch'] = getattr(torch, '__version__', None)
        env['torch_hip'] = getattr(getattr(torch, 'version', None), 'hip', None)
        env['gpu_available'] = bool(torch.cuda.is_available())
        if env['gpu_available']:
            env['gpu'] = torch.cuda.get_device_name(0)
            total = torch.cuda.get_device_properties(0).total_memory
            env['vram_gb'] = round(total / 1024 ** 3, 2)
    except Exception as exc:  # noqa: BLE001 - environment probe must not raise
        env['torch'] = None
        env['torch_error'] = type(exc).__name__
    rows = []
    for engine in VOICE_ENGINES:
        try:
            installed = importlib.util.find_spec(engine['module']) is not None
        except (ImportError, ValueError):
            installed = False
        rows.append({
            'slug': engine['slug'], 'name': engine['name'],
            'status': 'INSTALLED' if installed else 'NOT_INSTALLED',
            'installed': installed, 'module': engine['module'],
            'license': engine['license'], 'python_tested': engine['python_tested'],
            'windows': engine['windows'], 'amd': engine['amd'],
            'korean': engine['korean'], 'zero_shot': engine['zero_shot'],
            'source': engine['source'],
            'python_ok': env['python'] in engine['python_tested'],
            'measured': {'python': env['python'], 'torch': env['torch'],
                         'torch_hip': env['torch_hip'], 'gpu': env['gpu'],
                         'vram_gb': env['vram_gb']},
            'synthesis_verified': False,
            'commercial_use': 'UNVERIFIED',
            'note': ('음성 합성 결과는 실제로 생성해 사람이 청취해야 검증된다. '
                     '설치 여부만으로 품질을 확정하지 않는다.'),
        })
    return {'environment': env, 'engines': rows, 'measured_at': time.time(),
            'external_transfer': False,
            'scope': '로컬 환경 실측 + 공개 문서 근거이며 음성 품질/한국어 억양은 UNVERIFIED.'}


def voice_readiness(workspace_root, *, engine=None):
    """Separate "voice not registered" from "engine not installed"."""
    status = voice_status(workspace_root, engine=engine)
    report = probe_voice_engines()
    installed = [row['slug'] for row in report['engines']
                 if row['status'] == 'INSTALLED']
    registered = status.get('profile') is not None
    if not registered:
        next_step = ('사용자 본인 음성 3~10개(총 20초+)를 등록해야 합니다. '
                     '등록 전에는 기본 TTS를 사용자 음성으로 표시하지 않습니다.')
    elif not installed:
        next_step = ('음성 프로필은 있으나 로컬 음성 엔진이 설치되지 않았습니다. '
                     'GPT-SoVITS(Python 3.10/3.11) 또는 F5-TTS(Python 3.12 ROCm) 설치가 필요합니다.')
    else:
        next_step = '엔진 합성 어댑터 연결과 한국어 청취 검증이 남아 있습니다.'
    return {'user_voice': status['status'], 'user_voice_registered': registered,
            'engine': status.get('engine'), 'engines_installed': installed,
            'synthesis_verified': False, 'external_transfer': False,
            'next_step': next_step,
            'environment': report['environment']}


def voice_engine_report(store, task_id='system'):
    report = probe_voice_engines()
    store.event(task_id, 't5_voice_engines_probed', {
        'environment': report['environment'],
        'engines': [{'slug': row['slug'], 'status': row['status'],
                     'python_ok': row['python_ok'],
                     'synthesis_verified': row['synthesis_verified']}
                    for row in report['engines']]})
    return report


def _measure_audio(store, path, *, label='음성'):
    ffprobe, ffmpeg = shutil.which('ffprobe'), shutil.which('ffmpeg')
    if not ffprobe or not ffmpeg:
        raise Blocked('음성 품질 검사에는 로컬 FFmpeg/ffprobe가 필요합니다')
    target = Path(path)
    if not target.is_file() or target.stat().st_size == 0:
        raise Blocked(f'{label} 파일이 없습니다')
    duration, codecs = _ffprobe_json(ffprobe, target)
    if 'audio' not in codecs:
        raise Blocked(f'{label} 파일에 오디오 스트림이 없습니다')
    probe = subprocess.run([ffmpeg, '-hide_banner', '-i', str(target),
                            '-af', 'volumedetect', '-f', 'null', '-'],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           text=True, timeout=120, shell=False)
    mean = re.search(r'mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB', probe.stderr or '')
    peak = re.search(r'max_volume:\s*(-?\d+(?:\.\d+)?)\s*dB', probe.stderr or '')
    silence = subprocess.run([ffmpeg, '-hide_banner', '-i', str(target),
                              '-af', 'silencedetect=noise=-40dB:d=0.4',
                              '-f', 'null', '-'],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, timeout=120, shell=False)
    silent = sum(float(value) for value in
                 re.findall(r'silence_duration:\s*(\d+(?:\.\d+)?)', silence.stderr or ''))
    return {'path': str(target), 'duration_seconds': round(duration, 3),
            'mean_volume_db': float(mean.group(1)) if mean else None,
            'peak_volume_db': float(peak.group(1)) if peak else None,
            'silence_seconds': round(silent, 2),
            'sample_rate': _probe_sample_rate(ffprobe, target)}


def _probe_sample_rate(ffprobe, path):
    result = subprocess.run([ffprobe, '-v', 'error', '-select_streams', 'a:0',
                             '-show_entries', 'stream=sample_rate', '-of', 'json',
                             str(path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, timeout=30, shell=False)
    try:
        rows = json.loads(result.stdout or '{}').get('streams') or []
        return int(rows[0]['sample_rate']) if rows else None
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None


def register_user_voice(store, *, project_id, task_id, workspace_root, samples,
                        consent=False, engine='gpt-sovits', language='ko'):
    """Store, quality-check and preprocess the user's own voice samples locally.

    The originals are copied into the workspace profile and never uploaded.
    Consent is a hard prerequisite because the recordings are the user's voice.
    """
    ensure_schema(store)
    store.check_stop()
    if consent is not True:
        raise Blocked('사용자 음성 등록에는 본인 음성 사용 동의가 필요합니다')
    if engine not in {row['slug'] for row in VOICE_ENGINES}:
        raise Blocked('지원하지 않는 음성 엔진입니다: ' + str(engine))
    if not isinstance(samples, (list, tuple)) or not VOICE_MIN_SAMPLES <= len(samples) <= 10:
        raise Blocked(f'음성 샘플은 {VOICE_MIN_SAMPLES}~10개 파일이어야 합니다')
    root, profile_path = _voice_profile_path(workspace_root)
    source_dir = root / VOICE_PROFILE_DIR / 'samples'
    target_dir = root / VOICE_PROFILE_DIR / language
    source_dir.mkdir(parents=True, exist_ok=True)
    target_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        raise Blocked('사용자 음성 전처리에는 로컬 FFmpeg가 필요합니다')
    rows, problems = [], []
    total = 0.0
    for index, value in enumerate(samples, 1):
        path = Path(str(value))
        if not path.is_file():
            raise Blocked('음성 샘플 파일이 없습니다: ' + str(value))
        if path.suffix.lower() not in VOICE_SAMPLE_SUFFIXES:
            raise Blocked('지원하지 않는 음성 형식입니다: ' + path.suffix)
        measured = _measure_audio(store, path, label=f'{index}번 음성')
        total += measured['duration_seconds']
        if measured['duration_seconds'] < 3.0:
            problems.append(f'{index}번 샘플이 3초 미만입니다')
        if measured['duration_seconds'] > VOICE_MAX_SAMPLE_SECONDS:
            problems.append(f'{index}번 샘플이 {VOICE_MAX_SAMPLE_SECONDS}초를 넘습니다')
        if measured['mean_volume_db'] is None or measured['mean_volume_db'] < -40.0:
            problems.append(f'{index}번 샘플 평균 음량이 너무 낮습니다')
        if measured['peak_volume_db'] is not None and measured['peak_volume_db'] >= -0.1:
            problems.append(f'{index}번 샘플이 클리핑되었습니다')
        if measured['duration_seconds'] and \
                measured['silence_seconds'] / measured['duration_seconds'] > 0.5:
            problems.append(f'{index}번 샘플의 절반 이상이 무음입니다')
        copy = source_dir / f'sample-{index:02d}{path.suffix.lower()}'
        copy.write_bytes(path.read_bytes())
        wav = target_dir / f'sample-{index:02d}.wav'
        _run(store, [ffmpeg, '-y', '-hide_banner', '-loglevel', 'error', '-i', str(copy),
                     '-ac', '1', '-ar', '24000', '-c:a', 'pcm_s16le',
                     '-af', 'loudnorm=I=-16:TP=-1.5:LRA=11', str(wav)],
             timeout=120, label='사용자 음성 전처리')
        sha, size = _digest_file(wav)
        rows.append({'index': index, 'path': str(wav.relative_to(root)).replace('\\', '/'),
                     'sha256': sha, 'bytes': size,
                     'duration_seconds': round(measured['duration_seconds'], 3),
                     'sample_rate': measured['sample_rate'],
                     'mean_volume_db': measured['mean_volume_db'],
                     'peak_volume_db': measured['peak_volume_db'],
                     'original_sha256': hashlib.sha256(copy.read_bytes()).hexdigest()})
    if total < VOICE_MIN_TOTAL_SECONDS:
        problems.append(f'전체 음성 길이 {total:.1f}초가 최소 {VOICE_MIN_TOTAL_SECONDS:.0f}초 미만입니다')
    status = 'USER_VOICE_READY' if not problems else 'USER_VOICE_REJECTED'
    record = {'id': uuid.uuid4().hex, 'project_id': project_id, 'task_id': task_id,
              'engine': engine, 'language': language, 'samples': rows,
              'total_seconds': round(total, 2), 'consent': 'local_only',
              'local_only': True, 'external_transfer': False,
              'quality': {'problems': problems, 'checked': True},
              'status': status, 'created_at': time.time(),
              'scope': '사용자 본인 음성의 로컬 사본과 전처리 WAV이며 외부로 전송하지 않는다.'}
    temporary = profile_path.with_name(profile_path.name + '.tmp')
    temporary.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(temporary, profile_path)
    store.event(task_id, 't1_user_voice_registered', {
        'profile': record['id'], 'engine': engine, 'language': language,
        'samples': len(rows), 'total_seconds': record['total_seconds'],
        'status': status, 'problems': problems,
        'external_transfer': False,
        'sha256': [row['sha256'] for row in rows]})
    if problems:
        raise Blocked('사용자 음성 품질 검사를 통과하지 못했습니다: '
                      + '; '.join(problems)[:600])
    return record


def synthesize_user_voice(store, *, script, workspace_root, engine=None):
    """Refuse to fake a user-voice render when the local engine is not wired."""
    status = voice_status(workspace_root, engine=engine)
    if status['status'] == 'USER_VOICE_REQUIRED':
        raise Blocked('사용자 음성이 등록되지 않았습니다. 기본 TTS로 대체하되 사용자 '
                      '음성으로 표시하지 않습니다: ' + status.get('action', ''))
    if status['status'] != 'USER_VOICE_READY':
        raise Blocked('사용자 음성 엔진을 실제로 실행할 수 없습니다: '
                      f"{status.get('engine')} ({status['status']})")
    raise Blocked('사용자 음성 합성 어댑터가 아직 연결되지 않았습니다. '
                  '기본 TTS와 사용자 음성을 혼동하지 않도록 합성을 중단합니다.')


# --------------------------------------------------- visuals and assembly --

def _asset_path(root, value, suffixes, label):
    candidate = (root / str(value)).resolve()
    if not candidate.is_relative_to(root):
        raise Blocked(f'{label} 경로는 작업 폴더 안이어야 합니다: {value}')
    if not candidate.is_file():
        raise Blocked(f'{label} 파일이 없습니다: {value}')
    if candidate.suffix.lower() not in suffixes:
        raise Blocked(f'{label} 형식이 지원되지 않습니다: {candidate.suffix}')
    return candidate


def resolve_visuals(plan, *, workspace_root, assets=None, script=None):
    """Map the storyboard design onto the real script scenes.

    The storyboard covers the point scenes; the script also has a hook and an
    outro, so the plan is applied in order and the extra scenes get their own
    visual instead of silently mismatching the rendered timeline.
    """
    root = _validate_workspace_path(workspace_root or '')
    if not root or not root.is_dir():
        raise Blocked('시각 자료 계획에는 검증된 작업 폴더가 필요합니다')
    assets = assets or {}
    if not isinstance(assets, dict):
        raise Blocked('시각 자료는 장면 번호 → 파일 경로 형식이어야 합니다')
    storyboard = list(plan.get('storyboard') or [])
    design = []
    if script is not None:
        hook_kind = plan.get('hook_visual') if plan.get('hook_visual') in VISUAL_KINDS \
            else (storyboard[0].get('visual') if storyboard else 'slide')
        points = iter(storyboard)
        last = storyboard[-1] if storyboard else {'visual': 'slide'}
        for scene in script.get('scenes') or []:
            position = int(scene['index'])
            kind = scene.get('kind')
            if kind == 'hook':
                design.append(dict(last, index=position, asset_key=position + 1,
                                   visual=hook_kind))
            elif kind == 'outro':
                design.append(dict(last, index=position, asset_key=position + 1,
                                   visual='slide'))
            else:
                item = next(points, last)
                design.append(dict(item, index=position, asset_key=position + 1))
    else:
        design = storyboard
    rows, fallbacks, run, previous = [], 0, 0, None
    for item in design:
        index = int(item['index'])
        asset_key = item.get('asset_key', index)
        kind = item.get('visual') if item.get('visual') in VISUAL_KINDS else 'slide'
        value = (assets.get(asset_key) or assets.get(str(asset_key))
                 or assets.get(index) or assets.get(str(index)))
        source = None
        if kind in ASSET_KINDS:
            if not value:
                kind, fallbacks = 'slide', fallbacks + 1
            else:
                suffixes = VIDEO_SUFFIXES if kind == 'screen_recording' else \
                    VIDEO_SUFFIXES + IMAGE_SUFFIXES
                source = _asset_path(root, value, suffixes,
                                     '화면 녹화' if kind == 'screen_recording' else '사용자 자료')
        category = 'static' if kind in ('slide', 'chart') else 'asset'
        run = run + 1 if category == previous else 1
        previous = category
        rows.append({'scene': index, 'kind': kind,
                     'asset': (str(source.relative_to(root)).replace('\\', '/')
                               if source else None),
                     'asset_bytes': (source.stat().st_size if source else None),
                     'asset_sha256': (_digest_file(source)[0] if source else None),
                     'heading': item.get('heading'),
                     'purpose': item.get('purpose'),
                     'seconds': item.get('seconds'),
                     'fallback': kind == 'slide' and item.get('visual') in ASSET_KINDS,
                     'static_run': run if category == 'static' else 0})
    return {'scenes': rows, 'fallbacks': fallbacks,
            'distinct_kinds': sorted({row['kind'] for row in rows}),
            'longest_static_run': max([row['static_run'] for row in rows] or [0]),
            'assets': len([row for row in rows if row['asset']])}


def visual_failures(visuals, contract):
    failures = []
    if not visuals or not visuals.get('scenes'):
        return ['시각 자료 계획이 없습니다']
    if len(visuals['distinct_kinds']) < contract['visual_kinds_min']:
        failures.append(f'시각 자료가 {len(visuals["distinct_kinds"])}종류뿐입니다 '
                        f'(최소 {contract["visual_kinds_min"]}종류)')
    if visuals['longest_static_run'] > contract['static_run_max']:
        failures.append(f'정적 화면이 {visuals["longest_static_run"]}장 연속입니다 '
                        f'(최대 {contract["static_run_max"]}장)')
    return failures


def _cue_chunks(text, *, start, duration, contract):
    """Split one scene's narration into readable subtitle cues.

    The SPRINT 21 renderer emitted one cue per scene (12~16 seconds), which no
    viewer can read comfortably. Cues are packed by character count and given
    time in proportion to their characters, inside the contract limits.
    """
    width = contract['subtitle_line_chars']
    limit = width * 3
    units = [part.strip() for part in re.findall(r'[^.!?]+[.!?]?', _norm(text))
             if part.strip()] or [_norm(text)]
    pieces = []
    for unit in units:
        current = ''
        for word in unit.split():
            candidate = (current + ' ' + word).strip()
            if current and len(candidate.replace(' ', '')) > limit:
                pieces.append(current)
                current = word
            else:
                current = candidate
        if current:
            pieces.append(current)
    total = sum(len(piece.replace(' ', '')) for piece in pieces) or 1
    # A single sentence can still be longer than one readable cue.
    max_chars = max(8, int(contract['max_cue_seconds'] * total / max(duration, 0.1)))
    split = []
    for piece in pieces:
        if len(piece.replace(' ', '')) <= max_chars:
            split.append(piece)
            continue
        current = ''
        for word in piece.split():
            candidate = (current + ' ' + word).strip()
            if current and len(candidate.replace(' ', '')) > max_chars:
                split.append(current)
                current = word
            else:
                current = candidate
        if current:
            split.append(current)
    pieces = split
    sizes = [len(piece.replace(' ', '')) for piece in pieces]
    total = sum(sizes) or 1
    groups, current, chars = [], [], 0
    for piece, size in zip(pieces, sizes):
        estimate = duration * (chars + size) / total
        if current and estimate > contract['max_cue_seconds']:
            groups.append(current)
            current, chars = [], 0
        current.append(piece)
        chars += size
    if current:
        groups.append(current)
    rows, cursor = [], start
    for index, group in enumerate(groups):
        size = sum(len(piece.replace(' ', '')) for piece in group)
        span = duration * size / total
        end = start + duration if index == len(groups) - 1 else min(cursor + span,
                                                                    start + duration)
        rows.append({'start': round(cursor, 3), 'end': round(end, 3),
                     'text': ' '.join(group)})
        cursor = end
    return rows


def verify_subtitles(path, *, video_seconds, contract):
    """Readability and timing of the real SRT against the rendered video."""
    target = Path(path)
    if not target.is_file():
        raise Blocked('자막 파일이 없습니다: ' + str(path))
    text = target.read_text(encoding='utf-8')
    blocks = [block for block in re.split(r'\n\s*\n', text.strip()) if block.strip()]
    pattern = re.compile(r'(\d{2}):(\d{2}):(\d{2}),(\d{3})\s*-->\s*'
                         r'(\d{2}):(\d{2}):(\d{2}),(\d{3})')
    failures, cues = [], []
    limit = contract['subtitle_line_chars']

    def seconds(hour, minute, second, milli):
        return int(hour) * 3600 + int(minute) * 60 + int(second) + int(milli) / 1000

    for block in blocks:
        lines = block.splitlines()
        match = next((pattern.search(line) for line in lines if pattern.search(line)), None)
        if not match:
            failures.append('자막 블록에 시간 정보가 없습니다')
            continue
        start = seconds(*match.groups()[:4])
        end = seconds(*match.groups()[4:])
        body = [line for line in lines if line not in (match.group(0),)
                and not line.strip().isdigit()]
        plain = ' '.join(line.strip() for line in body if line.strip())
        if not plain:
            failures.append('자막 문장이 비어 있습니다')
            continue
        duration = end - start
        characters = len(plain.replace(' ', ''))
        cps = characters / duration if duration > 0 else 999.0
        cues.append({'start': round(start, 3), 'end': round(end, 3),
                     'duration': round(duration, 3), 'characters': characters,
                     'chars_per_second': round(cps, 2),
                     'max_line_chars': max((len(line) for line in body), default=0)})
        if end <= start:
            failures.append('자막 종료 시각이 시작보다 빠릅니다')
        if end > video_seconds + 0.5:
            failures.append('자막이 영상 길이를 넘어갑니다')
        if duration < contract['min_cue_seconds']:
            failures.append(f'자막 표시 시간 {duration:.2f}초가 너무 짧습니다')
        if duration > contract['max_cue_seconds']:
            failures.append(f'자막 표시 시간 {duration:.2f}초가 너무 깁니다')
        if cps > contract['max_cps']:
            failures.append(f'자막 읽기 속도 {cps:.1f}자/초가 기준 '
                            f'{contract["max_cps"]}자/초를 넘습니다')
        if max((len(line) for line in body), default=0) > limit:
            failures.append(f'자막 한 줄이 {limit}자를 넘습니다')
    for previous, current in zip(cues, cues[1:]):
        if current['start'] < previous['end'] - 0.01:
            failures.append('자막 큐가 겹칩니다')
            break
    if len(cues) < 2:
        failures.append('자막 큐가 2개 미만입니다')
    return {'path': str(path), 'cues': len(cues), 'failures': failures,
            'max_cps': max([row['chars_per_second'] for row in cues] or [0]),
            'max_chars_per_line': max([row['max_line_chars'] for row in cues] or [0]),
            'passed': not failures}


def verify_audio_sync(video, narration, *, tolerance=0.2):
    """Scene audio, padded clip and the reported timeline must agree."""
    tracks = {int(row['scene']): row for row in narration.get('tracks') or []}
    failures, rows, total = [], [], 0.0
    for scene in video.get('timeline') or []:
        index = int(scene['scene'])
        track = tracks.get(index)
        if not track:
            failures.append(f'{index}번 장면 음성이 없습니다')
            continue
        expected = round(float(track['duration_seconds']) + SCENE_PADDING_SECONDS, 3)
        drift = round(float(scene['duration']) - expected, 3)
        total += expected
        rows.append({'scene': index, 'audio_seconds': track['duration_seconds'],
                     'clip_seconds': scene['duration'], 'drift': drift})
        if abs(drift) > tolerance:
            failures.append(f'{index}번 장면 음성/영상 길이 차이 {drift:.3f}초')
    reported = float(video.get('expected_duration_seconds') or 0)
    if abs(total - reported) > tolerance:
        failures.append(f'장면 합 {total:.2f}초와 보고된 타임라인 {reported:.2f}초가 다릅니다')
    return {'scenes': rows, 'total_seconds': round(total, 3),
            'reported_seconds': reported, 'tolerance': tolerance,
            'failures': failures, 'passed': not failures}


def verify_audio_balance(store, narration, *, music=None):
    """Voice must stay clearly above background music, or music is recorded as none."""
    means = [row['mean_volume_db'] for row in narration.get('tracks') or []
             if row.get('mean_volume_db') is not None]
    voice = round(sum(means) / len(means), 2) if means else None
    if not music:
        return {'music': 'none', 'voice_mean_db': voice, 'delta_db': None,
                'status': 'N/A', 'failures': [],
                'note': '배경음을 사용하지 않아 균형 검증 대상이 없습니다.'}
    measured = _measure_audio(store, music, label='배경음')
    if measured['mean_volume_db'] is None or voice is None:
        return {'music': str(music), 'voice_mean_db': voice, 'delta_db': None,
                'status': 'UNVERIFIED', 'failures': ['음량을 측정할 수 없습니다']}
    delta = round(voice - measured['mean_volume_db'], 2)
    failures = []
    if not 6.0 <= delta <= 18.0:
        failures.append(f'음성과 배경음 차이 {delta}dB가 6~18dB를 벗어났습니다')
    return {'music': str(music), 'voice_mean_db': voice,
            'music_mean_db': measured['mean_volume_db'], 'delta_db': delta,
            'status': 'PASS' if not failures else 'FAIL',
            'failures': failures}


def license_record(dossier, *, voice, visuals, music=None):
    """Record usage rights per source/asset instead of claiming commercial safety."""
    sources = []
    for row in dossier.get('sources') or []:
        sources.append({
            'citation': row.get('citation'), 'title': row.get('title'),
            'url': row.get('url'),
            'usage': 'citation_and_summary',
            'license': 'UNKNOWN', 'commercial_use': 'UNVERIFIED',
            'note': '원문 라이선스를 확인하지 않았습니다. 상업적 이용 전 원문 약관 확인 필요.'})
    visual_rows = []
    for row in visuals.get('scenes') or []:
        kind = row.get('kind')
        visual_rows.append({
            'scene': row.get('scene'), 'kind': kind, 'asset': row.get('asset'),
            'usage': ('self_created_local_render' if kind in ('slide', 'chart')
                      else 'user_supplied'),
            'commercial_use': ('self_created' if kind in ('slide', 'chart')
                               else 'UNVERIFIED'),
            'note': ('로컬 Pillow 렌더링' if kind in ('slide', 'chart')
                     else '사용자 제공 자료이며 사용 권한은 사용자 책임입니다.')})
    voice_row = {
        'engine': voice.get('engine') or 'windows-system-speech',
        'owner': 'system_tts' if voice.get('status') != 'USER_VOICE_READY' else 'user',
        'usage': 'local_synthesis_no_external_transfer',
        'commercial_use': 'UNVERIFIED',
        'note': ('사용자 본인 음성 프로필' if voice.get('status') == 'USER_VOICE_READY'
                 else '기본 Windows SAPI 음성이며 사용자 목소리가 아닙니다.')}
    music_row = ('none' if not music else
                 {'engine': 'user_supplied', 'usage': 'background_music',
                  'commercial_use': 'UNVERIFIED',
                  'note': '사용자 제공 배경음이며 라이선스는 확인되지 않았습니다.'})
    return {'sources': sources, 'visuals': visual_rows, 'voice': voice_row,
            'music': music_row, 'commercial_ready': False,
            'uploaded': False,
            'note': '출처·음악 라이선스가 확인되지 않아 상업적 이용 가능으로 기록하지 않습니다.'}


# --------------------------------------------------------------- assembly --

def _render_scene_slide(path, width, height, font_path, heading, narration, footer, kind):
    """Chart scenes get a distinct number-badge layout, not a recoloured slide."""
    if kind != 'chart':
        return _render_slide(path, width, height, font_path, heading, narration, footer)
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as exc:
        raise Blocked('영상 슬라이드 렌더링에는 로컬 Pillow가 필요합니다') from exc
    image = Image.new('RGB', (width, height), (8, 40, 52))
    draw = ImageDraw.Draw(image)
    draw.rectangle([0, 0, width, 14], fill=(45, 212, 191))
    heading_font = ImageFont.truetype(font_path, 52)
    badge_font = ImageFont.truetype(font_path, 104)
    body_font = ImageFont.truetype(font_path, 30)
    footer_font = ImageFont.truetype(font_path, 24)
    numbers = re.findall(r'\d+(?:[.,]\d+)?%?', str(narration or ''))
    badge = numbers[0] if numbers else '핵심'
    draw.text((80, 110), badge[:12], font=badge_font, fill=(250, 204, 21))
    y = 240
    for line in _wrap_text(draw, heading, heading_font, width - 160)[:2]:
        draw.text((80, y), line, font=heading_font, fill=(248, 250, 252))
        y += 66
    y += 24
    for line in _wrap_text(draw, narration, body_font, width - 160)[:5]:
        draw.text((80, y), line, font=body_font, fill=(203, 213, 225))
        y += 44
    bar_top = height - 220
    draw.rectangle([80, bar_top, width - 80, bar_top + 28], fill=(15, 118, 110))
    ratio = 0.72 if numbers else 0.4
    draw.rectangle([80, bar_top, 80 + int((width - 160) * ratio), bar_top + 28],
                   fill=(45, 212, 191))
    draw.text((80, height - 70), footer, font=footer_font, fill=(148, 163, 184))
    image.save(path, 'PNG')


def compose_video_with_visuals(store, *, project_id, task_id, workspace_root, script,
                               narration, visuals, contract, agent_id='T1-3',
                               music=None):
    """Mux real per-scene visuals, audio and subtitles into one MP4."""
    ensure_schema(store)
    store.check_stop()
    agent = profile(agent_id)
    if agent['team_id'] != 'T1':
        raise Blocked('T1 유튜브 팀 프로필이 아닙니다')
    _check_tool(agent, 'media')
    if not isinstance(narration, dict) or narration.get('status') != 'NARRATION_READY':
        raise Blocked('검증된 음성(NARRATION_READY)이 필요합니다')
    root = _validate_workspace_path(workspace_root or '')
    if not root or not root.is_dir():
        raise Blocked('영상 저장에는 검증된 작업 폴더가 필요합니다')
    ffmpeg, ffprobe = shutil.which('ffmpeg'), shutil.which('ffprobe')
    if not ffmpeg or not ffprobe:
        raise Blocked('로컬 FFmpeg/ffprobe가 필요합니다')
    scenes = script.get('scenes') or []
    tracks = {int(track['scene']): track for track in narration.get('tracks') or []}
    if len(tracks) != len(scenes):
        raise Blocked('장면과 음성 트랙 수가 일치하지 않습니다')
    planned = {int(row['scene']): row for row in visuals.get('scenes') or []}
    if set(planned) != {int(scene['index']) for scene in scenes}:
        raise Blocked('시각 자료 계획이 장면과 일치하지 않습니다')
    font_path = _youtube_font(YOUTUBE_FONTS)
    width, height = (1080, 1920) if contract['aspect'] == '9:16' else (1280, 720)
    video_id = 'yt-' + hashlib.sha256(
        (project_id + task_id + script['id'] + narration['id']).encode()).hexdigest()[:12]
    folder = f'video/{video_id}'
    target_dir = (root / folder).resolve()
    if not target_dir.is_relative_to(root):
        raise Blocked('작업 폴더 밖에는 영상을 저장할 수 없습니다')
    target_dir.mkdir(parents=True, exist_ok=True)
    timeline, srt_lines, scene_media = [], [], []
    started = 0.0
    with tempfile.TemporaryDirectory(prefix='nexus-content-', dir=store.root) as temp:
        staging = Path(temp)
        inputs, filters, vlabels, alabels = [], [], [], []
        for index, scene in enumerate(scenes):
            track = tracks[int(scene['index'])]
            duration = round(float(track['duration_seconds']) + SCENE_PADDING_SECONDS, 3)
            visual = planned[int(scene['index'])]
            if visual.get('kind') in ASSET_KINDS and visual.get('asset'):
                asset = (root / visual['asset']).resolve()
                if not asset.is_file():
                    raise Blocked('시각 자료 파일이 없습니다: ' + visual['asset'])
                loop = '-loop' if asset.suffix.lower() in IMAGE_SUFFIXES else '-stream_loop'
                inputs += [loop, '1' if loop == '-loop' else '-1',
                           '-t', str(duration), '-i', str(asset)]
            else:
                slide = staging / f'slide-{index:02d}.png'
                footer = f"{script['title']} · 장면 {index + 1}/{len(scenes)}"
                _render_scene_slide(slide, width, height, font_path,
                                    scene.get('heading', ''),
                                    scene.get('narration', ''), footer,
                                    visual.get('kind'))
                inputs += ['-loop', '1', '-t', str(duration), '-i', str(slide)]
            audio = root / track['path']
            if not audio.is_file():
                raise Blocked('음성 트랙 파일이 없습니다: ' + track['path'])
            inputs += ['-i', str(audio)]
            fade = 0.25 if duration > 0.8 else 0.0
            filters.append(f'[{index * 2}:v]scale={width}:{height}:force_original_aspect_ratio='
                           f'increase,crop={width}:{height},setsar=1,fps=30,format=yuv420p,'
                           f'fade=t=in:st=0:d={fade:.2f},'
                           f'fade=t=out:st={max(duration - fade, 0):.2f}:d={fade:.2f}'
                           f'[v{index}]')
            filters.append(f'[{index * 2 + 1}:a]aresample=48000,'
                           f'apad=pad_dur={duration - float(track["duration_seconds"]):.3f}'
                           f'[a{index}]')
            vlabels.append(f'[v{index}]')
            alabels.append(f'[a{index}]')
            timeline.append({'scene': int(scene['index']), 'kind': scene.get('kind'),
                             'heading': scene.get('heading'), 'start': round(started, 3),
                             'duration': duration, 'narration': scene.get('narration'),
                             'citation': scene.get('citation'),
                             'visual': visual.get('kind'), 'asset': visual.get('asset'),
                             'audio': track['path'], 'audio_sha256': track['sha256']})
            scene_media.append({'scene': int(scene['index']), 'kind': visual.get('kind'),
                                'asset': visual.get('asset'),
                                'duration': duration})
            for chunk in _cue_chunks(scene.get('narration', ''), start=started,
                                     duration=duration, contract=contract):
                srt_lines.append((chunk['start'], chunk['end'], chunk['text']))
            started += duration
        audio_out = '[aout]'
        music_input = None
        if music:
            music_path = (root / str(music)).resolve()
            if not music_path.is_relative_to(root) or not music_path.is_file():
                raise Blocked('배경음 파일이 없습니다: ' + str(music))
            music_input = len(scenes) * 2
            inputs += ['-stream_loop', '-1', '-t', str(round(started, 3)),
                       '-i', str(music_path)]
            filters.append(f'[{music_input}:a]aresample=48000,volume=0.12[bgm]')
            audio_out = '[aout2]'
        filter_complex = (';'.join(filters) + ';' + ''.join(vlabels)
                          + f'concat=n={len(scenes)}:v=1:a=0[vout];'
                          + ''.join(alabels)
                          + f'concat=n={len(scenes)}:v=0:a=1[aout]')
        if music_input is not None:
            filter_complex += ';[aout][bgm]amix=inputs=2:duration=first:normalize=0[aout2]'
        srt_path = target_dir / 'subtitles.srt'
        srt_width = contract['subtitle_line_chars']
        srt_text = ''
        for number, (start, end, value) in enumerate(srt_lines, 1):
            srt_text += (f'{number}\n{_srt_timestamp(start)} --> {_srt_timestamp(end)}\n'
                         f'{_srt_text(value, srt_width)}\n\n')
        srt_path.write_text(srt_text, encoding='utf-8')
        output = staging / 'video.mp4'
        srt_input = len(scenes) * 2 + (1 if music_input is not None else 0)
        command = [ffmpeg, '-y', '-hide_banner', '-loglevel', 'error', *inputs,
                   '-i', str(srt_path), '-filter_complex', filter_complex,
                   '-map', '[vout]', '-map', audio_out,
                   '-map', f'{srt_input}:s',
                   '-c:v', 'libx264', '-preset', 'veryfast', '-r', '30',
                   '-c:a', 'aac', '-b:a', '128k', '-c:s', 'mov_text',
                   '-metadata:s:s:0', 'language=kor', '-shortest',
                   '-movflags', '+faststart', str(output)]
        _run(store, command, timeout=600, label='FFmpeg 영상 합성')
        if not output.is_file() or output.stat().st_size == 0:
            raise Blocked('FFmpeg가 MP4를 만들지 못했습니다')
        mp4_path = target_dir / 'video.mp4'
        mp4_path.write_bytes(output.read_bytes())
    measured, codecs = _ffprobe_json(ffprobe, mp4_path)
    if 'video' not in codecs or 'audio' not in codecs:
        raise Blocked('합성된 MP4에 비디오/오디오 스트림이 모두 있지 않습니다')
    expected = round(started, 3)
    if abs(measured - expected) > 1.5:
        raise Blocked(f'합성 영상 길이가 타임라인과 다릅니다: {measured:.2f}s vs {expected}s')
    video_sha, video_bytes = _digest_file(mp4_path)
    srt_sha, srt_bytes = _digest_file(srt_path)
    result = {'id': uuid.uuid4().hex, 'project_id': project_id, 'task_id': task_id,
              'team': 'T1', 'agent': agent_id, 'script_id': script['id'],
              'narration_id': narration['id'], 'path': f'{folder}/video.mp4',
              'sha256': video_sha, 'bytes': video_bytes,
              'duration_seconds': round(measured, 2),
              'expected_duration_seconds': expected,
              'subtitles': {'path': f'{folder}/subtitles.srt', 'sha256': srt_sha,
                            'bytes': srt_bytes, 'cues': len(srt_lines)},
              'timeline': timeline, 'scene_media': scene_media,
              'visuals': [{'scene': row['scene'], 'kind': row['kind'],
                           'asset': row['asset']} for row in scene_media],
              'width': width, 'height': height, 'aspect': contract['aspect'],
              'contract': contract['kind'], 'has_audio': True,
              'video_codec': 'h264', 'audio_codec': 'aac',
              'subtitle_codec': 'mov_text',
              'background_music': bool(music),
              'status': 'VIDEO_READY', 'created_at': time.time(),
              'scope': '장면별 실제 시각 자료 + 로컬 음성 + 자막을 로컬 FFmpeg로 합성했으며 '
                       '업로드하지 않는다.'}
    store.event(task_id, 't1_youtube_video_composed', {
        'video': result['id'], 'path': result['path'], 'sha256': video_sha,
        'duration_seconds': result['duration_seconds'],
        'contract': contract['kind'], 'visuals': result['visuals'],
        'subtitles': srt_sha, 'music': bool(music)})
    return result


# -------------------------------------------------------------- content QA --

def _accuracy_score(script, plan, sources):
    by_citation = {row['citation']: row for row in sources}
    scenes = [row for row in script.get('scenes') or [] if row.get('citation')]
    if not scenes:
        return 0, ['인용이 있는 장면이 없습니다']
    reasons, grounded = [], 0
    unsupported = 0
    for scene in scenes:
        number = scene.get('citation')
        if number not in by_citation:
            reasons.append(f'{scene.get("index")}번 장면의 출처가 자료집에 없습니다')
            continue
        missing = [token for token in _numbers(scene.get('narration'))
                   if token not in _numbers(by_citation[number]['content'])]
        tokens = re.findall(r'[가-힣]{2,}', str(scene.get('narration') or ''))
        linked = any(token in by_citation[number]['content'] for token in tokens)
        if missing:
            unsupported += len(missing)
            reasons.append(f'{scene.get("index")}번 장면 수치가 출처에 없습니다: '
                           + ', '.join(missing[:3]))
        elif linked:
            grounded += 1
        else:
            reasons.append(f'{scene.get("index")}번 장면이 출처와 연결되지 않습니다')
    score = round(15 * grounded / len(scenes))
    score = max(0, score - 3 * unsupported)
    if len({scene.get('citation') for scene in scenes}) < 2:
        score = max(0, score - 5)
        reasons.append('서로 다른 출처가 2개 미만입니다')
    claims = plan.get('claims') or []
    if claims:
        covered = 0
        for row in claims:
            quote_tokens = set(re.findall(r'[가-힣]{3,}', row.get('quote') or ''))
            if any(quote_tokens & set(re.findall(r'[가-힣]{3,}',
                                                str(scene.get('narration') or '')))
                   for scene in scenes):
                covered += 1
        if covered < len(claims):
            reasons.append(f'기획 근거 {len(claims)}건 중 {covered}건만 대본에 반영되었습니다')
    return score, reasons


def _editing_score(contract, visuals, subtitles, sync, video, thumbnail, balance):
    score, reasons = 15, []
    if len(visuals['distinct_kinds']) < contract['visual_kinds_min']:
        score -= 4
        reasons.append('시각 자료가 단조롭습니다')
    if visuals['longest_static_run'] > contract['static_run_max']:
        score -= 3
        reasons.append('정적 화면이 연속됩니다')
    if visuals.get('fallbacks'):
        score -= 2
        reasons.append(f'계획한 화면/자료 {visuals["fallbacks"]}장을 찾지 못했습니다')
    if not subtitles.get('passed'):
        score -= 4
        reasons.extend(subtitles.get('failures') or [])
    if not sync.get('passed'):
        score -= 3
        reasons.extend(sync.get('failures') or [])
    if balance.get('status') == 'FAIL':
        score -= 2
        reasons.extend(balance.get('failures') or [])
    expected = (1080, 1920) if contract['aspect'] == '9:16' else (1280, 720)
    if (video.get('width'), video.get('height')) != expected:
        score -= 2
        reasons.append('영상 해상도가 영상 계약과 다릅니다')
    if not thumbnail.get('path'):
        score -= 2
        reasons.append('썸네일이 없습니다')
    return max(0, score), reasons


def _title_score(plan, script, thumbnail, contract):
    score, reasons = 10, []
    titles = plan.get('title_candidates') or []
    if len(titles) < 5:
        score -= 2
        reasons.append('제목 후보가 5개 미만입니다')
    title = str(script.get('title') or '')
    if not 4 <= len(title) <= 60:
        score -= 2
        reasons.append('최종 제목 길이가 4~60자가 아닙니다')
    if not _contains_topic(title, plan.get('topic')):
        score -= 2
        reasons.append('최종 제목에 주제가 없습니다')
    if len(str(plan.get('differentiation') or '')) < 10:
        score -= 1
        reasons.append('차별화 문장이 없습니다')
    if len(_words(plan.get('hook'))) > contract['hook_max_words']:
        score -= 2
        reasons.append('3초 후킹이 계약 단어 수를 넘습니다')
    if not thumbnail.get('korean_glyphs'):
        score -= 2
        reasons.append('썸네일 한글 글리프가 검증되지 않았습니다')
    return max(0, score), reasons


def _voice_score(voice, narration):
    if voice.get('status') != 'USER_VOICE_READY' or not voice.get('user_voice_available'):
        return None, ['사용자 음성 미등록: 기본 TTS를 사용자 목소리로 평가하지 않습니다'], \
            'USER_VOICE_REQUIRED'
    means = [row['mean_volume_db'] for row in narration.get('tracks') or []
             if row.get('mean_volume_db') is not None]
    score, reasons = 10, []
    if not means or min(means) < -40.0:
        score -= 4
        reasons.append('일부 장면 음량이 너무 낮습니다')
    if any(float(row['duration_seconds']) <= 0.3 for row in narration.get('tracks') or []):
        score -= 3
        reasons.append('너무 짧은 음성 트랙이 있습니다')
    return max(0, score), reasons or ['사용자 음성으로 합성된 음성입니다'], 'MEASURED'


def _reviewer_payload(plan, script, video, narration, subtitles, reviewer_model):
    scenes = '\n'.join(
        f'- {row.get("heading")}: {_untrusted(row.get("narration"), 400)}'
        for row in script.get('scenes') or [])
    return (f'주제: {plan.get("topic")}\n목표 시청자: {plan["audience"]["primary"]} '
            f'({plan["audience"]["level"]})\n가치 약속: {plan["value"]["promise"]}\n'
            f'차별화: {plan.get("differentiation")}\n3초 후킹: {plan.get("hook")}\n'
            f'제목 후보: {", ".join(str(row.get("title")) for row in plan.get("title_candidates") or [])}\n'
            f'최종 제목: {script.get("title")}\n'
            f'영상: {video.get("duration_seconds")}초, 장면 {len(script.get("scenes") or [])}개, '
            f'자막 {subtitles.get("cues")}큐, 최대 {subtitles.get("max_cps")}자/초\n'
            f'장면 낭독:\n{scenes}\n\n'
            '위 자료만 보고 시청 가치(20), 후킹(15), 스토리텔링(15)을 채점하세요. '
            '근거와 수정 요청을 한국어로 쓰세요.')


def review_content(store, *, project_id, task_id, plan, script, video, narration,
                   subtitles, sync, visuals, thumbnail, dossier, voice, contract,
                   producer_model=None, reviewer_model=None, attempts=2, balance=None):
    """Independent content QA; the producer model never scores its own work."""
    ensure_schema(store)
    store.check_stop()
    agent = profile('T4-3')
    if agent['team_id'] != 'T4':
        raise Blocked('T4 콘텐츠 QA 팀 프로필이 아닙니다')
    _check_tool(agent, 'review')
    reviewer_model = reviewer_model or local_ai.CODER
    if reviewer_model not in local_ai.local_models():
        raise Blocked(f'허용되지 않은 검수 모델입니다: {reviewer_model}')
    if producer_model and reviewer_model == producer_model:
        raise Blocked('제작 모델과 검수 모델이 같아 독립 검수가 아닙니다: ' + reviewer_model)
    if reviewer_model == plan.get('model'):
        raise Blocked('제작 모델과 검수 모델이 같아 독립 검수가 아닙니다: ' + reviewer_model)
    sources = dossier.get('sources') or []
    if balance is None:
        balance = verify_audio_balance(store, narration)
    accuracy, accuracy_reasons = _accuracy_score(script, plan, sources)
    editing, editing_reasons = _editing_score(contract, visuals, subtitles, sync,
                                              video, thumbnail, balance)
    title, title_reasons = _title_score(plan, script, thumbnail, contract)
    voice_score, voice_reasons, voice_source = _voice_score(voice, narration)
    user = _reviewer_payload(plan, script, video, narration, subtitles, reviewer_model)
    verdict, failures = None, []
    for attempt in range(1, attempts + 1):
        try:
            verdict = local_ai.chat_json(store, task_id=task_id, model=reviewer_model,
                                         system=REVIEWER_SYSTEM, user=user,
                                         schema=CONTENT_REVIEW_SCHEMA, max_tokens=1400,
                                         temperature=0.2, role='t4_content_reviewer')
        except InfrastructureError:
            raise
        except Blocked as exc:
            failures = [str(exc)[:300]]
            store.event(task_id, 't4_content_qa_invalid',
                        {'attempt': attempt, 'reason': failures[0]})
            continue
        failures = _verdict_failures(verdict)
        if failures:
            store.event(task_id, 't4_content_qa_invalid',
                        {'attempt': attempt, 'reasons': failures})
            continue
        break
    if verdict is None or failures:
        raise Blocked('콘텐츠 QA 심사 응답이 기준을 충족하지 못했습니다: '
                      + '; '.join(failures)[:600])
    scored = {
        'value': (int(verdict['value']['score']), str(verdict['value']['reason']),
                  str(verdict['value']['fix'])),
        'hook': (int(verdict['hook']['score']), str(verdict['hook']['reason']),
                 str(verdict['hook']['fix'])),
        'story': (int(verdict['story']['score']), str(verdict['story']['reason']),
                  str(verdict['story']['fix'])),
    }
    local = {'accuracy': (accuracy, '; '.join(accuracy_reasons) or '모든 주장이 출처와 연결됨',
                          '출처에 없는 수치·문장을 제거하고 인용을 보강하세요'),
             'editing': (editing, '; '.join(editing_reasons) or '자막·시각·동기화가 기준을 통과',
                         '자막 길이와 화면 다양성을 조정하세요'),
             'title': (title, '; '.join(title_reasons) or '제목 후보와 썸네일이 기준을 통과',
                       '제목 후보를 늘리고 주제를 제목에 포함하세요')}
    items = []
    for spec in CONTENT_QA_ITEMS:
        key, maximum = spec['key'], spec['max']
        if key == 'voice':
            items.append(dict(spec, score=voice_score, reason='; '.join(voice_reasons),
                              fix=None if voice_score is not None else
                              '사용자 음성 파일을 등록하고 로컬 음성 엔진을 연결하세요',
                              measured=voice_source))
            continue
        value, reason, fix = scored.get(key) or local.get(key)
        capped = min(max(0, int(value)), maximum)
        item = dict(spec, score=capped, reason=reason, fix=fix, measured=spec['source'])
        if key == 'hook' and float(_hook_seconds(narration)) > 5.0:
            item['score'] = min(capped, 10)
            item['reason'] = (reason + f' (실제 후킹 음성 {_hook_seconds(narration):.1f}초로 '
                                       '3초 후킹 설계보다 깁니다)')
        items.append(item)
    # Deterministic requirement/stack fidelity: a script that talks about npm
    # while the delivered app is Python standard library fails here even when
    # every other score is high.
    script_text = ' '.join(str(row.get('narration') or '')
                           for row in script.get('scenes') or [])
    stack = qa.stack_terms(plan.get('topic'))
    items.extend(qa.fidelity_items(script_text, required=stack['required'],
                                   forbidden=stack['forbidden'], stage='script'))
    scored = qa.score(items, pass_percent=PASS_PERCENT,
                      min_item_ratio=MIN_ITEM_RATIO)
    percent, earned, available = (scored['score_percent'], scored['earned'],
                                  scored['available'])
    passed, failed_stage = scored['passed'], scored['failed_stage']
    record = {'id': uuid.uuid4().hex, 'project_id': project_id, 'task_id': task_id,
              'team': 'T4', 'agent': 'T4-3', 'plan': plan['id'],
              'script': script['id'], 'video_sha256': video['sha256'],
              'items': items, 'earned': earned, 'available': available,
              'score_percent': percent, 'pass_percent': PASS_PERCENT,
              'weak_items': scored['weak_items'],
              'fix_requests': scored['fix_requests'][:8], 'failed_stage': failed_stage,
              'strengths': [str(row)[:200] for row in verdict.get('strengths') or []][:5],
              'producer_model': plan.get('model'), 'reviewer_model': reviewer_model,
              'independent': True, 'voice_verified': voice_score is not None,
              'voice_status': voice.get('status'),
              'passed': passed, 'status': 'CONTENT_QA_PASSED' if passed else 'CONTENT_QA_FAILED',
              'uploaded': False, 'requires_human_approval': True,
              'created_at': time.time(),
              'scope': '기술 T5/T4 검수와 분리된 콘텐츠 QA이며, 점수 근거와 수정 요청을 함께 남긴다.'}
    store.event(task_id, 't4_content_qa_reviewed' if passed else 't4_content_qa_rejected', {
        'qa': record['id'], 'score_percent': percent, 'earned': earned,
        'available': available, 'passed': passed, 'weak': record['weak_items'],
        'reviewer_model': reviewer_model, 'producer_model': plan.get('model'),
        'failed_stage': failed_stage, 'voice_status': voice.get('status'),
        'fix_requests': record['fix_requests']})
    return record


def _hook_seconds(narration):
    for row in narration.get('tracks') or []:
        if int(row.get('scene', -1)) == 0:
            return float(row.get('duration_seconds') or 0.0)
    return 0.0


def _verdict_failures(verdict):
    failures = []
    if not isinstance(verdict, dict):
        return ['심사 응답이 JSON 객체가 아닙니다']
    for key, label in (('value', '시청 가치'), ('hook', '후킹'), ('story', '스토리텔링')):
        row = verdict.get(key)
        if not isinstance(row, dict):
            failures.append(f'{label} 점수가 없습니다')
            continue
        try:
            score = int(row.get('score'))
        except (TypeError, ValueError):
            failures.append(f'{label} 점수가 정수가 아닙니다')
            continue
        maximum = next(item['max'] for item in CONTENT_QA_ITEMS if item['key'] == key)
        if not 0 <= score <= maximum:
            failures.append(f'{label} 점수는 0~{maximum}이어야 합니다: {score}')
        if len(_text(row.get('reason'))) < 8:
            failures.append(f'{label} 근거가 너무 짧습니다')
        if len(_text(row.get('fix'))) < 4:
            failures.append(f'{label} 수정 요청이 없습니다')
    return failures


def write_content_artifacts(store, *, project_id, task_id, workspace_root, video,
                            plan, visuals, qa, licenses, voice, alignment, titles,
                            contract):
    """Persist the plan, QA record and license sheet next to the video."""
    root = _validate_workspace_path(workspace_root or '')
    # `_refs` rejects backslashes, so the artifact record keeps POSIX separators.
    folder = str(Path(video['path']).parent).replace('\\', '/')
    directory = (root / folder).resolve()
    if not directory.is_relative_to(root):
        raise Blocked('작업 폴더 밖에는 콘텐츠 문서를 저장할 수 없습니다')
    files = {}
    payloads = {
        'content-plan.json': {'plan': plan, 'visuals': visuals, 'alignment': alignment,
                              'titles': titles, 'voice': voice,
                              'contract': {key: contract[key] for key in
                                           ('kind', 'aspect', 'target_seconds')}},
        'content-qa.json': qa,
        'licenses.json': licenses,
    }
    for name, payload in payloads.items():
        path = directory / name
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
        files[name] = {'path': f'{folder}/{name}', 'sha256': _digest_file(path)[0],
                       'bytes': path.stat().st_size}
    lines = [f'# {plan["title"]}', '',
             f'- 주제: {plan["topic"]}',
             f'- 계약: {plan["contract_label"]} {plan["target_seconds"]}초 '
             f'({plan["aspect"]})',
             f'- 목표 시청자: {plan["audience"]["primary"]} ({plan["audience"]["level"]})',
             f'- 가치 약속: {plan["value"]["promise"]}',
             f'- 차별화: {plan["differentiation"]}',
             f'- 3초 후킹: {plan["hook"]}', '', '## 제목 후보', '']
    for row in plan['title_candidates']:
        lines.append(f'- {row["title"]} — {row["why"]}')
    lines += ['', '## 장면과 근거', '']
    for row in plan['storyboard']:
        visual = next((item for item in visuals['scenes']
                       if int(item['scene']) == int(row['index'])), {})
        lines.append(f'### {row["index"]}. {row["heading"]} '
                     f'({row["seconds"]}초, {visual.get("kind")})')
        lines.append('')
        lines.append(f'- 목적: {row["purpose"]}')
        lines.append(f'- 주장: {row["claim"]} (출처 [{row["citation"]}])')
        lines.append('')
    lines += ['## 콘텐츠 QA', '',
              f'- 점수: {qa["earned"]}/{qa["available"]} ({qa["score_percent"]}%)',
              f'- 판정: {qa["status"]}']
    for row in qa['items']:
        score = '미완료' if row['score'] is None else f'{row["score"]}/{row["max"]}'
        lines.append(f'- {row["label"]}: {score} — {row["reason"]}')
    if qa['fix_requests']:
        lines += ['', '## 수정 요청', '']
        lines += [f'- {item}' for item in qa['fix_requests']]
    lines += ['', '## 사용 권한', '',
              f'- 상업적 이용 확인: {licenses["commercial_ready"]}',
              '- 출처 라이선스는 UNVERIFIED이며 상업적 이용 전 원문 약관 확인이 필요합니다.',
              f'- 음성: {licenses["voice"]["owner"]} '
              f'(외부 전송 {voice.get("external_transfer", False)})']
    md = directory / 'content-plan.md'
    md.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    files['content-plan.md'] = {'path': f'{folder}/content-plan.md',
                                'sha256': _digest_file(md)[0],
                                'bytes': md.stat().st_size}
    store.event(task_id, 't1_content_artifacts_written', {
        'plan': plan['id'], 'qa': qa['id'],
        'files': {name: row['sha256'] for name, row in files.items()}})
    return files


# --------------------------------------------------------------- workflow --

def run_content_workflow(store, *, project_id, task_id, topic, workspace_root,
                         contract='long', target_seconds=None, aspect=None,
                         sources=None, dossier=None, model=None, reviewer_model=None,
                         assets=None, music=None, audience=None, competitor_notes=None,
                         qa_rounds=2):
    """Plan -> script -> voice -> visuals -> independent content QA, with rework.

    The existing technical pipeline (T5 file measurement and T4 citation review)
    is kept in place; content QA runs after it and neither replaces nor relaxes it.
    """
    from .organization import propose_growth, share_memory, verification_chain

    ensure_schema(store)
    store.check_stop()
    contract_def = content_contract(contract, target_seconds=target_seconds, aspect=aspect)
    seconds = contract_def['target_seconds']
    root = _validate_workspace_path(workspace_root or '')
    if not root or not root.is_dir():
        raise Blocked('영상 제작에는 검증된 작업 폴더가 필요합니다')
    if dossier is None:
        if sources is None:
            from .youtube_studio import research_topic_web
            dossier = research_topic_web(store, project_id=project_id, task_id=task_id,
                                         topic=topic, model=model)
        else:
            from .youtube_studio import _dossier_from_sources
            dossier = _dossier_from_sources(store, project_id=project_id, task_id=task_id,
                                            topic=topic, sources=sources)
    elif (dossier.get('project_id') != project_id or dossier.get('task_id') != task_id
          or dossier.get('status') != 'RESEARCH_VERIFIED'):
        raise Blocked('재개에 사용할 유튜브 자료집이 일치하지 않습니다')
    dossier_archive = _archive_dossier(root, dossier)
    producer = model or local_ai.MODEL
    feedback = None
    plan = script = narration = video = thumbnail = package = tested = review = None
    content_qa = None
    round_no = 1
    for round_no in range(1, max(1, qa_rounds) + 1):
        store.check_stop()
        plan = plan_content(store, project_id=project_id, task_id=task_id, topic=topic,
                            dossier=dossier, model=producer, target_seconds=seconds,
                            contract=contract_def['kind'], audience=audience,
                            competitor_notes=competitor_notes, feedback=feedback)
        script = write_script(store, project_id=project_id, task_id=task_id, topic=topic,
                              dossier=dossier, model=producer, target_seconds=seconds,
                              content_plan=plan)
        voice = voice_status(root)
        speech_script, normalized = _speech_scenes(script)
        pronunciation = [pronunciation_report(row.get('narration'))
                         for row in script.get('scenes') or []]
        stored_voice = next((row for row in speech_script['scenes']
                             if row.get('index') == 0), {})
        narration = synthesize_narration(store, project_id=project_id, task_id=task_id,
                                         workspace_root=root, script=speech_script)
        narration['script_id'] = script['id']
        narration['pronunciation'] = {
            'normalized_scenes': normalized,
            'unsupported_latin': sorted({token for row in pronunciation
                                         for token in row['unsupported_latin']}),
            'status': 'CHECKED' if normalized else 'NOT_NEEDED',
            'intonation': 'UNVERIFIED',
            'note': '숫자 독음은 한국어로 변환했고, 억양은 사용자 음성 청취 전에는 '
                    '검증하지 않는다.'}
        store.event(task_id, 't1_youtube_pronunciation_checked', {
            'normalized_scenes': normalized,
            'unsupported_latin': narration['pronunciation']['unsupported_latin'],
            'hook_text': _untrusted(stored_voice.get('narration'), 120)})
        visuals = resolve_visuals(plan, workspace_root=root, assets=assets,
                                  script=script)
        video = compose_video_with_visuals(
            store, project_id=project_id, task_id=task_id, workspace_root=root,
            script=script, narration=narration, visuals=visuals,
            contract=contract_def, music=music)
        thumbnail = make_thumbnail(store, project_id=project_id, task_id=task_id,
                                   workspace_root=root, script=script, video=video,
                                   aspect=contract_def['aspect'])
        subtitles = verify_subtitles(root / video['subtitles']['path'],
                                     video_seconds=video['duration_seconds'],
                                     contract=contract_def)
        sync = verify_audio_sync(video, narration)
        balance = verify_audio_balance(
            store, narration,
            music=str((root / music).resolve()) if music else None)
        licenses = license_record(dossier, voice=voice, visuals=visuals, music=music)
        package = build_package(store, project_id=project_id, task_id=task_id,
                                workspace_root=root, script=script, video=video,
                                narration=narration, thumbnail=thumbnail,
                                dossier=dossier)
        tested = verify_package(store, project_id=project_id, task_id=task_id,
                                workspace_root=root, video=video, narration=narration,
                                thumbnail=thumbnail, package=package)
        review = review_package(store, project_id=project_id, task_id=task_id,
                                workspace_root=root, script=script, video=video,
                                narration=narration, package=package, dossier=dossier)
        alignment = plan_alignment(plan, script)
        titles = planned_titles(plan, script)
        content_qa = review_content(
            store, project_id=project_id, task_id=task_id, plan=plan, script=script,
            video=video, narration=narration, subtitles=subtitles, sync=sync,
            visuals=visuals, thumbnail=thumbnail, dossier=dossier, voice=voice,
            contract=contract_def, producer_model=producer,
            reviewer_model=reviewer_model, balance=balance)
        if content_qa['passed']:
            break
        store.event(task_id, 't1_content_quality_rework', {
            'round': round_no, 'score_percent': content_qa['score_percent'],
            'failed_stage': content_qa['failed_stage'],
            'weak': content_qa['weak_items'],
            'fix_requests': content_qa['fix_requests'],
            'reason': '콘텐츠 QA 기준 미달로 실패 단계부터 제한 재작업'})
        feedback = '; '.join([f'{row["label"]}: {row["reason"]}'
                              for row in content_qa['items']
                              if row['score'] is not None
                              and row['score'] < row['max']]
                             + content_qa['fix_requests'])[:900]
    artifacts = write_content_artifacts(
        store, project_id=project_id, task_id=task_id, workspace_root=root,
        video=video, plan=plan, visuals=visuals, qa=content_qa, licenses=licenses,
        voice=voice, alignment=alignment, titles=titles, contract=contract_def)
    files = [video['path'], video['subtitles']['path'], thumbnail['path'],
             package['json_path'], package['markdown_path']] + \
            [row['path'] for row in artifacts.values()]
    test_evidence = (f"T5 재측정: {tested['duration_seconds']}초, 평균 음량 "
                     f"{tested['mean_volume_db']}dB, 자막 {tested['subtitle_cues']}큐, "
                     f"sha256 {tested['sha256'][:16]}…")
    qa_evidence = (f"T4 콘텐츠 QA {content_qa['earned']}/{content_qa['available']} "
                   f"({content_qa['score_percent']}%), "
                   f"판정 {content_qa['status']}")
    chain = verification_chain(store, project_id=project_id, task_id=task_id,
                               artifact_refs=files, test_evidence=test_evidence,
                               qa_evidence=qa_evidence, owner_team='T1')
    growth = propose_growth(store, team_id='T1', agent_id='T1-3', kind='skill',
                            name='시청자 가치 기반 유튜브 기획·제작·콘텐츠 QA',
                            content=('시청자/문제/가치 기획 → 주장-근거 스토리보드 → '
                                     '장면별 시각 자료 → 콘텐츠 QA 독립 채점'),
                            source=f'task:{project_id}/{task_id}')
    share_memory(store, scope='project', name=f'youtube-content:{project_id}', value={
        'topic': topic, 'title': plan['title'], 'video': video['path'],
        'sha256': video['sha256'], 'content_qa': content_qa['id'],
        'score_percent': content_qa['score_percent'], 'voice': voice['status'],
        'plan': artifacts['content-plan.json']['path'],
        'sources': [row['url'] for row in dossier['sources']],
        'status': 'CONTENT_READY_FOR_HUMAN_REVIEW' if content_qa['passed']
                  else 'CONTENT_QA_FAILED'}, source=f'task:{project_id}/{task_id}',
        confidence=1)
    status = ('CONTENT_READY_FOR_HUMAN_REVIEW' if content_qa['passed']
              else 'CONTENT_QA_FAILED')
    return {'dossier': dossier, 'dossier_archive': dossier_archive, 'plan': plan,
            'script': script, 'narration': narration, 'voice': voice,
            'visuals': visuals, 'video': video, 'thumbnail': thumbnail,
            'package': package, 't5_verification': tested, 'qa_review': review,
            'content_qa': content_qa, 'subtitles': subtitles, 'sync': sync,
            'audio_balance': balance, 'licenses': licenses,
            'alignment': alignment, 'titles': titles, 'artifacts': artifacts,
            'handoffs': chain, 'growth': growth, 'rounds': round_no,
            'status': status, 'blocked': not content_qa['passed'],
            'publish_started': False, 'uploaded': False,
            'requires_human_approval': True}
