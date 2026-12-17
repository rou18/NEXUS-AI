"""Bounded auto-repair policy (SPRINT 18-C2, P0-2).

One content defect used to consume the only repair the worker had, so a second
defect (for example a CDN link, then a failing app test) stopped the whole task
even though both were repairable. Repair is now classified and finite:

- a content defect the worker can fix is repaired up to ``LOCAL_LIMIT`` times
  with the same worker;
- the same defect repeated is a strategy problem: the worker gets up to
  ``STRATEGY_LIMIT`` strategy changes (a different approach or a smaller step)
  instead of repeating an identical fix;
- a failure the worker cannot fix (check contract, policy, STOP, credential,
  missing environment, transport) is never retried and stays BLOCKED for a human
  with the exact reason.

The budget is stored in the task, so it survives a restart and a resume never
resets it.
"""
import re

from .state import InfrastructureError

LOCAL_LIMIT = 3
STRATEGY_LIMIT = 2

_TRANSPORT = re.compile(
    r'연결|시간\s*초과|timeout|offline|네트워크|자원|메모리|디스크|설치가\s*필요|'
    r'공급자|API\s*키|모델.*없|credential', re.I)
_POLICY = re.compile(
    r'승인|권한|계약|작업\s*폴더|변경으로\s*재개|STOP|긴급\s*중단|스키마|금지|차단|'
    r'단계\s*밖|밖의\s*(?:파일|경로|행동|명령)|검사\s*기준|완료\s*기준|work\s*folder', re.I)


def classify(reason):
    """Return 'content', 'policy' or 'infrastructure' for one failure reason."""
    if isinstance(reason, InfrastructureError):
        return 'infrastructure'
    text = str(reason)
    if _TRANSPORT.search(text):
        return 'infrastructure'
    if _POLICY.search(text):
        return 'policy'
    return 'content'


def normalize(reason):
    """Signature of one defect, so a repeated failure is recognised."""
    text = re.sub(r'\b[0-9a-f]{8,}\b', ' ', str(reason))
    text = re.sub(r'\d+', '#', text)
    return re.sub(r'\s+', ' ', text).strip()[:300].casefold()


class Repair:
    """Finite repair budget recorded in one task."""

    def __init__(self, task, *, enabled=True, local_limit=LOCAL_LIMIT,
                 strategy_limit=STRATEGY_LIMIT):
        state = task.get('repair')
        if not isinstance(state, dict):
            state = {'content': 0, 'strategy': 0, 'signatures': []}
        task['repair'] = state
        self.task = task
        self.last_strategy_change = False
        self.enabled = bool(enabled)
        self.local_limit = local_limit if enabled else 0
        self.strategy_limit = strategy_limit if enabled else 0

    @property
    def used(self):
        state = self.task['repair']
        return (int(state.get('content') or 0), int(state.get('strategy') or 0))

    @property
    def attempts_limit(self):
        """Worker calls allowed: the first try plus the content repairs."""
        return 1 + self.local_limit

    def allow_repair(self, reason):
        """Record one repair for a repairable reason; False when the budget is spent."""
        if not self.enabled:
            return False
        content, strategy = self.used
        if content >= self.local_limit:
            return False
        state = self.task['repair']
        signature = normalize(reason)
        signatures = [str(item) for item in state.get('signatures') or []]
        if signature in signatures:
            if strategy >= self.strategy_limit:
                return False
            state['strategy'] = strategy + 1
            state['signatures'] = [signature]
            self.last_strategy_change = True
        else:
            state['signatures'] = (signatures + [signature])[-self.local_limit:]
        state['content'] = content + 1
        return True

    def summary(self):
        content, strategy = self.used
        return (f'내용 수정 {content}/{self.local_limit}회, '
                f'전략 변경 {strategy}/{self.strategy_limit}회를 사용했습니다')

    def feedback(self, reason, files=()):
        """Repair note that keeps the approved contract and names the real failure."""
        text = ('검증 실패. 승인된 경로·검사 계약을 유지하고 다음 오류를 수정하세요: '
                + str(reason)[:1800])
        if files:
            text += '\n작업 폴더에 실제로 있는 파일: ' + ', '.join(sorted(files)[:40])
            text += '\n없는 모듈·패키지를 import하지 말고, 위 파일만 사용하세요.'
        if self.last_strategy_change:
            text += ('\n같은 오류가 반복되었습니다. 같은 수정을 반복하지 말고 전략을 바꾸세요: '
                     '실패한 파일만 다시 쓰고, 테스트 기대값을 실제 구현과 맞추고, '
                     '없는 의존성은 추가하지 말고 제거하세요.')
        return text
