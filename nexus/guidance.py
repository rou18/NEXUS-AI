"""Reviewed, bounded guidance. Upstream files/scripts are NEVER loaded at runtime.

These are NEXUS-specific notes, not full implementations of upstream skills.
Only cards with confirmed upstream license records are retained in the public
alpha. See THIRD_PARTY_NOTICES.md for attribution and excluded cards.
"""
from .state import Blocked, digest

# ponytail: deterministic keyword matching, at most two cards; no extra model call.
CARDS = [
    ('systematic-debugging', 'Superpowers · 원인 분석',
     ('오류', '버그', '실패', 'debug', 'bug', 'error'),
     '문제의 재현 조건과 실제 근거를 먼저 구분한다. 관찰하지 않은 원인을 단정하지 않는다. 가장 작은 수정과 그 수정이 문제를 해결했는지 확인할 검사를 제안한다. 허용되지 않은 실행이나 파일 읽기를 했다고 말하지 않는다.'),
    ('react-best-practices', 'Vercel · React 성능',
     ('react', 'next.js', 'nextjs', '리액트'),
     'React 코드 제안에서는 불필요한 순차 요청, 큰 번들, 중복 데이터 전달을 우선 살핀다. 필요 없는 상태와 메모화를 추가하지 않는다. 현재 NEXUS는 npm 설치나 React 빌드를 실행할 수 없으므로 작성된 텍스트 검사와 실제 실행 검증을 구분한다.'),
    ('frontend-design', 'Anthropic · 화면 설계',
     ('화면', '디자인', 'frontend', 'ui', '랜딩'),
     '화면의 사용자와 목적에 맞춰 글자 크기, 색상, 여백을 일관되게 정한다. 핵심 행동이 명확하고 작은 화면에서도 읽히도록 제안한다. 현재는 코드나 설계 문서 작성만 가능하다. 브라우저로 보거나 렌더링을 검증했다고 주장하지 않는다.'),
    ('test-driven-development', 'Superpowers · 테스트 설계',
     ('테스트', 'test', '함수', 'function'),
     '요구 동작을 구체적인 입력과 기대 결과로 먼저 표현한다. 정상 사례와 경계 사례를 포함한다. NEXUS의 python_syntax 검사는 실행 성공의 증거가 아니다. arithmetic 검사는 지원하는 단일 순수 산술 함수에만 사용한다. 지원하지 않는 검사를 꾸며내지 않는다.'),
    ('writing-plans', 'Superpowers · 작업 계획',
     ('계획', 'plan', '단계'),
     '목표를 작고 검증 가능한 단계로 나눈다. 각 단계의 파일, 기대 결과, 완료 확인 방법을 명확히 한다. 현재 허용된 텍스트 읽기/쓰기와 고정 명령 범위를 지키고 불필요한 파일과 의존성을 추가하지 않는다.'),
    ('verification-before-completion', 'Superpowers · 완료 검증',
     ('검증', '점검', '확인', 'verify', 'check'),
     '완료 여부는 실제 검사 근거로 판단한다. 파일 내용 요구에는 정확한 text_equals 검사를 사용한다. 검사 결과를 예상으로 대체하지 않는다. 파일 작성 성공, 문법 검사, 실제 프로그램 실행은 서로 다른 결과이므로 구분한다.'),
]


def catalog():
    return [{'id': ident, 'title': title} for ident, title, _, _ in CARDS]


def select(goal, requested=None):
    known = {row[0] for row in CARDS}
    if requested is not None:
        if (not isinstance(requested, list) or not 1 <= len(requested) <= 2
            or any(not isinstance(x, str) for x in requested)):
            raise Blocked('스킬은 1~2개 ID 또는 none으로 지정하세요')
        if requested == ['none']: return []
        if any(x not in known for x in requested):
            raise Blocked('등록되지 않은 스킬 ID')
    result = []
    for ident, title, keywords, text in CARDS:
        if (ident in requested if requested is not None else any(k in goal.casefold() for k in keywords)):
            result.append({'id': ident, 'guidance': text, 'sha256': digest(text)})
    return result[:2]
