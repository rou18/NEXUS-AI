"""Deterministic quality review for written deliverables.

The reviewer is separate from the author: it reads the finished file and scores
structure, topic, stack fidelity, measured numbers and source honesty. Nothing
here is tied to one trial sentence — the topic, the stack and the allowed
numbers come from the request, so a draft about another subject or another
technology fails the same way.

A failed item is never averaged away: every item must be perfect to pass.
"""
import datetime
import re

from . import qa

URL = re.compile(r'https?://[^\s)\]>"]+|www\.[^\s)\]>"]+')
PLACEHOLDER = re.compile(r'(?i)\bTODO\b|\[미정\]|작성\s*예정|placeholder|<[^>\n]{2,30}>')
DIGITS = re.compile(r'\d+')
# SPRINT 32: a digit inside a file name, module, version or identifier is not
# a numeric claim. Mask those before looking for measured quantities.
IDENTIFIER = re.compile(
    r'https?://\S+'
    r'|\b[\w./-]*\d[\w./-]*\.(?:py|md|json|mp4|srt|mjs|js|css|html|db|zip|png|jpe?g)\b'
    r'|\b(?:sha256|sqlite3|mp4|h264|h265|aac|utf-?8|http2?|web3|srt|api\d*)\b'
    r'|\bv?\d+(?:\.\d+){1,3}\b'
    r'|\b[TDRD]\d+(?:-\d+)?\b'
    r'|\[\d+\]'
    r'|\b[0-9a-f]{12,}\b'
    r'|\b\d{4}\s?[-./년]\s?\d{1,2}\s?[-./월]\s?\d{1,2}\b'
    r'|\b\d+:\d{2}(?::\d{2})?\b')
QUANTITY = re.compile(
    r'(?<![\w.])(\d[\d,]*(?:\.\d+)?)\s*'
    r'(%|퍼센트|초|분|시간|원|개|건|명|배|자|MB|GB|KB|TB|ms|fps|회|종|단계|장면|줄|페이지)')


def _item(key, label, ok, detail, stage='content'):
    return {'key': key, 'label': label, 'max': 10, 'score': 10 if ok else 0,
            'stage': stage, 'detail': detail,
            'fix': None if ok else detail}


def _body(text):
    """Prose only: headings, time codes and markers are structure, not claims."""
    lines = [line for line in str(text).splitlines()
             if not line.lstrip().startswith('#')]
    body = '\n'.join(lines)
    return re.sub(r'\(\d+:\d+[–-]\d+:\d+\)', '', body)


def _claims(text):
    """Sentences that assert something checkable.

    A citation written after the final period (`합니다. [1]`) belongs to the
    sentence it cites, so the split must not separate the two.
    """
    return [part.strip() for part in
            re.split(r'(?<=[.!?。！？])\s+(?!\[\d+\])|\n+', str(text))
            if part.strip()]


def _day_key(value):
    """YYYYMMDD for the common date spellings, or None.

    Live research stores the page's own date as `published_at`; a draft cites
    it as `date`. Both spellings and a full ISO timestamp are normalized to the
    same day key so one correct citation cannot be rejected as unsourced.
    """
    text = str(value or '')
    match = re.search(r'(20\d{2})\s?[-./년]\s?(\d{1,2})\s?[-./월]\s?(\d{1,2})', text)
    if match:
        try:
            year, month, day = (int(part) for part in match.groups())
            return datetime.date(year, month, day).strftime('%Y%m%d')
        except ValueError:
            return None
    return None


def _quantity_claims(text):
    """Sentences that assert a real quantity, not an identifier or a date."""
    rows = []
    for part in _claims(_body(text)):
        masked = IDENTIFIER.sub(' ', part)
        values = [match.group(1) + match.group(2)
                  for match in QUANTITY.finditer(masked)]
        if not values:
            values = re.findall(r'(?<![\w.])\d{1,3}(?:,\d{3})+(?![\w.])', masked)
        if values:
            rows.append({'sentence': part.strip()[:200], 'values': values})
    return rows


def _source_days(sources):
    keys = set()
    for row in sources:
        if not isinstance(row, dict):
            continue
        key = _day_key(row.get('date') or row.get('published_at'))
        if key:
            keys.add(key)
    return keys


def review(text, *, kind, request, topic=None, facts=None, sources=None,
           today=None, min_chars=None, min_subheads=3,
           script_chars=(900, 1800)):
    """Score one finished artifact and return the stored QA row shape."""
    text = str(text or '')
    body = _body(text)
    facts = facts or {}
    sources = sources or []
    items = []

    minimum = min_chars if min_chars is not None else (800 if kind == 'blog' else script_chars[0])
    items.append(_item('length', '본문 분량',
                       len(re.sub(r'\s+', '', body)) >= minimum,
                       '%d자 (기준 %d자)' % (len(re.sub(r'\s+', '', body)), minimum)))
    if kind == 'blog':
        subheads = len([line for line in text.splitlines() if line.lstrip().startswith('##')])
        items.append(_item('subheads', '소제목 3개 이상', subheads >= min_subheads,
                           '소제목 %d개' % subheads))
    elif kind == 'script':
        low, high = script_chars
        spoken = len(re.sub(r'\s+', '', body))
        items.append(_item('duration', '낭독 분량', low <= spoken <= high,
                           '%d자 (기준 %d~%d자)' % (spoken, low, high)))
        scenes = len(re.findall(r'(?m)^(?:\[|##|###|장면|Scene)', text))
        items.append(_item('scenes', '장면 구성', scenes >= 5, '장면 표시 %d개' % scenes))
    items.append(_item('no_placeholder', '미완성 자리표시자 없음',
                       not PLACEHOLDER.search(text), '자리표시자 문구가 없습니다'
                       if not PLACEHOLDER.search(text) else '미완성 문구가 있습니다'))

    items.extend(qa.topic_items(topic or request, text))

    stack = qa.stack_terms(request)
    required = tuple(stack['required']) + tuple(facts.get('required_terms') or ())
    forbidden = tuple(stack['forbidden']) + tuple(facts.get('forbidden_terms') or ())
    items.extend(qa.fidelity_items(text, required=required, forbidden=forbidden))

    allowed = facts.get('numbers')
    if allowed is not None:
        found = set(DIGITS.findall(body))
        unknown = sorted(found - {str(number) for number in allowed}, key=lambda v: int(v))
        items.append(_item('numbers_grounded', '수치 근거 일치', not unknown,
                           '측정값에 없는 수치: ' + ', '.join(unknown[:8]) if unknown
                           else '모든 수치가 측정 사실에 있음'))

    urls = URL.findall(text)
    if sources:
        known = {str(row.get('url')) for row in sources if row.get('url')}
        unknown = [url for url in urls if not any(url in item or item in url for item in known)]
        items.append(_item('links_verified', '링크가 확인된 출처와 일치', not unknown,
                           '확인되지 않은 링크: ' + ', '.join(unknown[:5]) if unknown
                           else '모든 링크가 확인된 출처입니다'))
        known_days = _source_days(sources)
        bad = []
        for part in _claims(text):
            for stamp in re.findall(r'20\d{2}[-./년]\s?\d{1,2}[-./월]\s?\d{1,2}', part):
                if _day_key(stamp) not in known_days:
                    bad.append(stamp)
        items.append(_item('dates_sourced', '날짜가 출처와 일치', not bad,
                           '출처에 없는 날짜: ' + ', '.join(sorted(set(bad))[:5]) if bad
                           else '모든 날짜가 확인된 출처에 있습니다'))
        allowed = {str(number).replace(',', '')
                   for number in (facts.get('numbers') or [])}
        uncited = []
        for row in _quantity_claims(body):
            if re.search(r'\[\d+\]', row['sentence']):
                continue
            cores = {re.sub(r'[^\d.]', '', value) for value in row['values']}
            if cores and cores <= allowed:
                continue
            uncited.append(row['sentence'])
        items.append(_item('claims_cited', '수치 주장에 출처 표기', not uncited,
                           ('출처 없는 수치 주장 %d건: %s'
                            % (len(uncited), ' / '.join(uncited[:3]))) if uncited
                           else '수치 주장에 출처 번호가 있습니다'))
    else:
        # Without a verified source list, naming one is a false citation.
        claims = [word for word in ('출처', '인용', '링크') if word in text]
        items.append(_item('citations_honest', '없는 출처·인용 없음',
                           not urls and not claims,
                           '외부 URL/출처 표현: ' + ', '.join(urls + claims)
                           if urls or claims else '외부 URL/출처 인용 없음'))

    feature_terms = [str(term) for term in (facts.get('feature_terms') or [])]
    if feature_terms:
        unsupported = []
        for part in _claims(body):
            if not re.search(r'지원|제공|가능', part) or re.search(r'\[\d+\]', part):
                continue
            if any(word in part for word in ('출처', '자료', '링크', '정보', '안내')):
                continue
            if not any(term.casefold() in part.casefold() for term in feature_terms):
                unsupported.append(part.strip()[:120])
        items.append(_item('feature_claims', '구현에 없는 기능 주장 없음',
                           not unsupported,
                           ('구현 자료에 없는 기능 주장: ' + ' / '.join(unsupported[:3]))
                           if unsupported else '모든 기능 주장이 구현 자료와 일치'))

    if today is not None:
        current = today if isinstance(today, datetime.date) else datetime.date.fromisoformat(str(today))
        future = []
        for part in _claims(body):
            for match in re.finditer(r'(20\d{2})\s?[-./년]\s?(\d{1,2})\s?[-./월]\s?(\d{1,2})', part):
                year, month, day = (int(value) for value in match.groups())
                try:
                    if datetime.date(year, month, day) > current:
                        future.append(match.group(0))
                except ValueError:
                    future.append(match.group(0))
        items.append(_item('no_future_dates', '미래 날짜 없음', not future,
                           '미래 날짜: ' + ', '.join(future[:5]) if future
                           else '미래 날짜가 없습니다'))

    scored = qa.score(items, pass_percent=90.0, min_item_ratio=1.0)
    return {
        'schema': 1, 'kind': kind, 'checker': 'nexus.content_qa (deterministic)',
        'author': None, 'passed': scored['passed'],
        'score': scored['score_percent'],
        'available': scored['available'], 'earned': scored['earned'],
        'checks': [{'name': row['key'], 'label': row['label'],
                    'ok': row['score'] == row['max'],
                    'detail': row.get('detail')} for row in items],
        'items': items,
        'fix_requests': scored['fix_requests'],
    }
