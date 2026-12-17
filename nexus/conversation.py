"""Conversational intent is a proposal; approval and policy remain human-owned."""
import re
import unicodedata
from .state import Blocked

ALIASES={
    '상태':('진행 상황','지금 어디까지 했어','현재 상태 알려줘','진행 상황 알려줘','얼마나 진행됐어','어디까지 됐어'),
    '계속':('이어서','이어서 해','재개','계속해','계속해줘','계속 진행해','계속 진행해줘','이어서 해줘','하던 것 마저 해줘','멈춘 작업 이어서 해줘'),
    '중단':('그만해','멈춰','멈춰줘','중단해줘','지금 중단해','지금 당장 멈춰','모두 멈춰줘','stop'),
    '계획 승인':('이 계획을 승인할게','이 계획 승인할게','검토한 계획을 승인합니다'),
    '중단 해제':('중단을 해제해줘',),
    '완료 확인':('결과를 확인했고 완료 처리해줘',),
    '실패 단계 다시 시도':('실패한 단계만 다시 시도해줘',),
    '도움말':('안녕','안녕하세요','뭘 할 수 있어','무엇을 할 수 있어'),
    '팀 검토':('팀으로 검토해줘','에이전트 팀으로 검토해줘'),
    '현재 결과 검토':('너가 검토해 그리고 완성해','네가 검토해 그리고 완성해','이 결과를 검토하고 완성해줘'),
}

INTENTS = ('chat', 'status', 'resume', 'task', 'capability', 'team_review', 'review_current',
           'blog', 'editor')

# Read-only report questions must not become a new project. The user UAT
# turned "지금까지 지시한 모든 업무 보고" into a 'NEXUS AI 전체 계획' project.
REPORT = re.compile(
    r'(?:지금까지|그동안|지금|현재)\s*(?:내가\s*)?(?:각\s*팀에\s*)?(?:지시한\s*)?(?:모든\s*)?'
    r'(?:업무|작업)(?:를|을|들|의|가)?\s*(?:모두|전부|전체|현황)?\s*'
    r'(?:확인|조회|보고|정리|요약)')
INVEST_REPORT = re.compile(r'투자|코인|비트코인|주가|etf|포트폴리오')
INVEST_CONFIRM = re.compile(r'보고서(?:를|의|가)?\s*(?:확인|검토|보여|알려)'
                             r'|검수\s*결과(?:를|가)?\s*(?:확인|알려)')
INVEST_NEW = re.compile(r'만들|제작|작성|지시|분석하도록|조사하고|새로|다시\s*분석')
ORG = re.compile(r'조직|팀\s*구성|팀별|각\s*팀|부서|팀이\s*하는')
ORG_ENDING = re.compile(r'설명|알려|어떻게|뭐야|무엇|정리|구성|구성돼|되어\s*있|이뤄|나눠져|나뉘|하는\s*일')
EXECUTE_GUARD = re.compile(r'만들|제작|작성|실행|진행|개발|구현|써\s*줘|써줘')
WRITE_GUARD = re.compile(r'\.(?:txt|md|py|mjs|cjs|js|html|css|json)\b|라고\s*(?:써|적)'
                         r'|써\s*줘|써줘|작성해\s*줘|파일에')
# "지금 무엇을 할 수 있어?" used to reach the conversation model, which
# answered from the previous blocked task instead of the feature registry.
CAPABILITY_QUESTION = re.compile(
    r'(?:무엇|뭘|뭐|어떤\s*것|무슨\s*일)(?:을|를|들)?\s*(?:할\s*수\s*있|할\s*줄|가능)'
    r'|(?:기능|능력)(?:은|이|을|를)?\s*(?:뭐|무엇|어떤|어디까지|있(?:어|나|나요|습니까|는지)|알려)'
    r'|(?:지원|가능한)\s*(?:기능|업무|작업)')

BLOG_SUBJECT = re.compile(r'블로그|blog|원고|포스트')
BLOG_ACTION = re.compile(r'써\s*줘|써줘|써\s*봐|작성해|작성\s*해|작성하|집필|글\s*써|글을\s*써|원고\s*써|만들어\s*줘|만들어줘|생성해\s*줘|생성해줘|생성하'
                         r'|write|draft')
BLOG_ONLY_ACTION = re.compile(r'^(?:조사|검색|리서치|자료|알아봐|찾아|확인|검수|검토|리뷰)(?:해서|하고|한|만|해|해줘|해\s*줘)?$')
EDITOR_SUBJECT = re.compile(r'(?:블로그|워드프레스|wordpress)\s*편집기|편집기')
EDITOR_ACTION = re.compile(r'열어|열|띄워|띄|채워|채|넣어|넣|입력|올려|보여|작성')
EDITOR_PUBLISH = re.compile(r'게시|발행|publish')
BLOG_TOPIC_PATTERNS = (
    re.compile(r'["“”\'‘’]([^"“”\'‘’]{2,120})["“”\'‘’]'),
    # "주제로 글을 써줘" means the topic is *before* 주제로, so a bare 주제
    # must require an explicit particle/colon here; otherwise it captures "로 ...".
    re.compile(r'(?:주제|토픽|키워드)\s*(?:는|은|이|가|:)\s*([^.!?]{2,120})'),
    re.compile(r'([^.!?]{2,120}?)\s*(?:주제|토픽|키워드)\s*(?:로|으로)'),
    re.compile(r'([^.!?]{2,120}?)\s*(?:에\s*대한|에\s*대해|에\s*관한|에\s*관해)\s*'
               r'(?:블로그|글|원고|포스트|써|작성|내용|정보)'),
    re.compile(r'[:：]\s*([^.!?]{2,120})'),
    re.compile(r'(?i)\babout\s+([^.!?]{2,120})'),
    re.compile(r'^(?:블로그팀[이가은를]*\s*)?([^.!?]{2,120}?)\s*'
               r'(?:블로그\s*글|블로그글|원고|포스트|글)\s*(?:을|를)?\s*'
               r'(?:써|작성|쓰|만들|생성)'),
    re.compile(r'([^.!?]{2,120}?)\s*(?:블로그|blog)\s*(?:글|포스트|원고)?\s*'
               r'(?:써|작성|쓰|만들|생성)'),
)

# A question about shipped capabilities can be answered even when inference is offline.
# Match a question ending, so a request to build something goes to the normal planner.
PRODUCT = re.compile(r'사무실|오피스|office|에이전트|팀장|nexus|(?:여러|다중|멀티)ai|ai들')
CAPABILITY_ENDING = re.compile(
    r'(?:(?:완성|완료|구현)(?:된거야|된건가요|되었나요|됐나요|됐어|됐니|됐나|됐습니까)'
    r'|(?:인원|몇명|역할).{0,24}(?:정하나요|정하는거야|어떻게정해|배치하나요|배분하나요)'
    r'|(?:함께|협업|동시|병렬|분담).{0,40}(?:수있나요|수있어|가능해|가능한가요|하는거야|하나요|작동해|하니))$'
)

def command_for(text):
    def key(value):return re.sub(r'\s+','',unicodedata.normalize('NFKC',value).strip().rstrip('.!?。！？')).casefold()
    normalized=key(text)
    for command,aliases in ALIASES.items():
        if normalized in {key(s) for s in (command,*aliases)}:return command
    if PRODUCT.search(normalized) and CAPABILITY_ENDING.search(normalized):
        return '시스템 기능'
    flat = re.sub(r'\s+', ' ', unicodedata.normalize('NFKC', text).strip()).casefold()
    if (CAPABILITY_QUESTION.search(flat) and not WRITE_GUARD.search(flat)
            and not EXECUTE_GUARD.search(flat)):
        return '시스템 기능'
    if not WRITE_GUARD.search(flat) and not EXECUTE_GUARD.search(flat):
        if REPORT.search(flat):
            return '전체 업무 보고'
        if (INVEST_REPORT.search(flat) and INVEST_CONFIRM.search(flat)
                and not INVEST_NEW.search(flat)):
            return '투자 보고 확인'
        if ORG.search(flat) and ORG_ENDING.search(flat):
            return '조직 구성'
    if EDITOR_SUBJECT.search(flat) and EDITOR_ACTION.search(flat) \
            and not EDITOR_PUBLISH.search(flat):
        return '블로그 편집기'
    if BLOG_SUBJECT.search(flat) and BLOG_ACTION.search(flat):
        return '블로그 작성'
    return None


def _clean_topic(value):
    value = re.sub(r'\s+', ' ', value).strip().strip('"\'“”‘’[](){}')
    value = re.sub(r'^(?:블로그|유튜브|blog|youtube)(?:팀)?(?:와|과|랑)?\s*'
                   r'(?:유튜브|블로그|youtube|blog)?(?:팀)?[이가은를]*\s*', '', value,
                   flags=re.IGNORECASE)
    value = re.sub(r'^(?:협업해서|협업해|협업|함께|같이)\s*', '', value)
    value = re.sub(r'\s*(?:에\s*대한|에\s*대해|에\s*관한|에\s*관해|주제|토픽|키워드)\s*$', '', value)
    value = re.sub(r'\s*(?:로|으로)\s*$', '', value)
    value = re.sub(r'\s*(?:블로그\s*글|블로그글|원고|포스트|글|콘텐츠)\s*(?:을|를)?\s*'
                   r'(?:써\s*줘|써줘|써|작성해\s*줘|작성해줘|작성|쓰|만들어\s*줘|만들어줘|만들|'
                   r'생성해\s*줘|생성해줘|생성|집필해\s*줘|집필해줘|집필)?\s*$', '', value)
    value = re.sub(r'\s*(?:써\s*줘|써줘|작성해\s*줘|작성해줘|작성|집필|써|쓰)\s*$', '', value)
    value = re.sub(r'\s*(?:좀|하나|한\s*편|새로|새로운|제발)\s*', ' ', value)
    value = re.sub(r'\s+', ' ', value).strip().strip('"\'“”‘’.,!?。！？')
    return value if 2 <= len(value) <= 120 else ''


def blog_topic(text):
    """Extract the topic from a natural-language blog request without extra commands."""
    if not isinstance(text, str):
        return ''
    flat = re.sub(r'\s+', ' ', unicodedata.normalize('NFKC', text).strip())
    for pattern in BLOG_TOPIC_PATTERNS:
        match = pattern.search(flat)
        if not match:
            continue
        topic = _clean_topic(match.group(1))
        if topic and not BLOG_ONLY_ACTION.match(topic) and BLOG_ACTION.search(topic) is None:
            return topic
    return ''

# Verified shipped features, not a plan. A capability answer must describe
# what the code actually does and where it stops; repeating the old CH02
# development notice was a user UAT failure.
FEATURES = (
    ('대화', '로컬 모델이 요청을 분류하고 현재 작업·승인 상태와 함께 답합니다.'),
    ('블로그', '공개 웹 조사→원고→T4 사실검수→게시 초안. 실제 게시는 사람 승인 전 하지 않습니다.'),
    ('유튜브', '조사→대본→로컬 TTS 음성→MP4·자막·썸네일·패키지. 실제 업로드는 하지 않습니다.'),
    ('개발', '격리 컨테이너에서 실제 실행 검사·QA·오류 재작업을 합니다. 운영 배포는 하지 않습니다.'),
    ('투자', '무료 공개 시세 90일·백테스트·T5 재계산·T4 위험 검수 보고서. 실거래·주문은 하지 않습니다.'),
    ('조직', '총괄 1·팀장 6·팀원 30의 논리 프로필로 업무를 배분하고 인계·성장 기록을 남깁니다.'),
    ('상태', 'SQLite에 작업·이벤트·승인·체크포인트를 기록하고 STOP·timeout·재개를 검사합니다.'),
)
LIMITS = (
    'CH02 픽셀 사무실의 실제 UI/API 전체 연결과 운영 인수 검증은 아직 미완성입니다.',
    '실제 외부 게시·업로드·거래·결제와 운영 배포는 사람 승인 없이 수행하지 않습니다.',
    '분산 운영·미니 PC·원격 제어와 37개 모델 동시 로드는 지원하지 않습니다.',
)


def organization_answer(teams, *, head=1, leads=6, members=30):
    """Describe the real 37-profile organization, not a planned feature."""
    lines = [f'조직: 총괄 {head}명, 팀장 {leads}명, 팀원 {members}명 '
             f'(총 {head + leads + members}명)',
             '총괄은 요청 분석·분류·배정·우선순위·조정과 최종 보고를 맡습니다.']
    for row in teams or []:
        if row.get('team_id') == 'HQ':
            continue
        lines.append(f"{row['team_id']} {row['name']} — {row['purpose']} "
                     f"(팀장 1명·팀원 {row['members'] - 1}명)")
    lines.append('각 팀장은 담당자 배정·진행·재검수·재배정을 맡고, QA(T4)는 결과와 기준을 '
                 '독립 검수합니다. 팀 검토에서는 담당자들이 읽기 전용으로 검토하고 팀장이 종합합니다.')
    return '\n'.join(lines)


def capability_answer(current, *, team_development, team_runs, team_size, teams=None):
    lines = ['현재 구현된 기능과 한계입니다. 계획이 아니라 실제 동작 기준입니다.',
             '기능: ' + '; '.join(f'{name} — {text}' for name, text in FEATURES)]
    if teams:
        lines.append(organization_answer(teams))
    lines.append('한계: ' + ' '.join(LIMITS))
    lines.append(('팀 개발을 지원하는 단계에서는 팀장이 요청과 승인된 파일을 보고 필요한 역할과 인원을 정해 업무를 나눕니다. '
                  '각 담당자는 별도 모델 호출로 일하고, 로컬 동시 실행 슬롯은 두 개입니다. 제출물을 합쳐 실행 검사와 검수를 거칩니다.'
                  if team_development else '현재 설정에서는 개발 단계를 순서대로 실행합니다. 팀 개발 설정은 꺼져 있습니다.'))
    lines.append('팀 검토에서는 담당자들에게 읽기 전용 검토를 맡기고 팀장이 결과를 종합합니다. '
                 '팀의 실제 배정과 진행 기록은 Run-Team-Office.cmd에서 볼 수 있습니다.')
    steps = (current.get('project_plan') or {}).get('steps', [])
    if steps:
        count = current.get('step_cursor', 0)
        line = f'현재 작업의 단계 진행률은 {count}/{len(steps)}입니다.'
        if len(steps) == 1:
            line += ' 범위는 ' + steps[0]['title'] + '입니다.'
        paths = list(current.get('result_files') or {})
        if paths:
            line += ' 결과 파일은 ' + ', '.join(paths[:3]) + (f' 외 {len(paths)-3}개' if len(paths) > 3 else '') + '입니다.'
        lines.append(line)
    if current:
        lines.append(f'이 작업 ID에 기록된 팀 실행은 {team_runs}건입니다.')
        if team_size:
            lines.append(f'가장 최근 실행의 활동 기록에는 팀장을 포함해 {team_size}명이 등장합니다.')
    return '\n'.join(lines)


def review_reply(receipt):
    """Display the persisted execution outcome; model prose cannot set project status."""
    run_id = receipt['run_id']
    if receipt['status'] == 'REVIEWED':
        return 'CHAT', f"팀 검토 의견\n{receipt['synthesis']}\n검토 기록 {run_id}"
    roles = [receipt['dispatch'], *receipt['agents'], receipt['lead']]
    reason = next((role['error'] for role in roles if role and role.get('error')), None)
    stopped = receipt['status'] == 'STOPPED'
    message = '팀 검토를 중단했습니다.' if stopped else '팀 검토를 마치지 못했습니다.'
    return ('STOPPED' if stopped else 'BLOCKED'), '\n'.join(filter(None, (message, reason, f'검토 기록 {run_id}')))

SYSTEM='''당신은 한국어 로컬 AI 조수 NEXUS의 대화 해석기입니다. JSON의 user가 지금 사용자가 한 말입니다.
가장 중요한 규칙: user의 의도를 분류하세요. current_task의 과거 오류나 이전 목표를 지금 요청으로 오해하지 마세요.
현재 작업이 BLOCKED여도 사용자가 재개를 요청하면 resume, 다른 도구 제작을 요청하면 task입니다.
실행 가능 여부와 승인 여부는 별도 프로그램이 검사하므로 당신이 의도를 바꾸지 마세요.

intent 선택:
- capability: 사무실이나 시스템 전체의 완성 여부, 여러 AI가 실제로 동시에 일하는지, 파트마다 몇 명이 맡고 팀장이 어떻게 역할·인원을 배분하는지, 이 제품의 기능/구조/제약을 묻는다. 현재 작업 진도와 별개다.
- status: 특정 작업이나 단계의 진행률, 완료한 부분, 남은 부분을 묻는다. 실제 저장 상태가 별도로 표시된다.
- blog: 블로그팀에게 특정 주제의 블로그 글·원고·포스트 작성을 요청한다. 주제가 함께 있으면 실제 조사와 집필을 시작한다.
- editor: 이미 만든 게시 초안을 실제 블로그 편집기에 입력해 달라는 요청. 게시(publish)를 요청하는 것은 editor 의도가 아니다.
- team_review: 여러 담당자/역할/AI에게 나누어 검토나 분석을 요청한다. 팀 협력이 가능한지 묻는 것은 capability다. 팀으로 파일을 만들거나 변경해 달라는 요청은 task다.
- review_current: 방금 만든 결과나 하던 작업을 네가 검토하거나 마무리해 달라는 후속 요청. 새 결과물을 명시하면 task다. 완료 승인은 별개다.
- resume: 하던 일을 계속/재개하라는 요청. '해 줄래?', '부탁해' 같은 의문형 부탁도 요청이다.
- task: 새 파일, 프로그램, 도구 등의 제작/수정을 요청한다. 현재 작업이 있어도 새 결과를 요청하면 task.
- chat: 이유/방법 설명, 일반 질문, 인사, 모호한 동의. 알려진 정보로 짧고 친절하게 답한다.
예: '그 작업을 마저 처리해 주겠어?' => resume; '새로 시작하지 말고 이어가' => resume.
예: '일기장 앱을 만들어 주겠니?' => task; '얼마나 끝났니?' => status.
예: '왜 실패했는지 알려줘' => chat; '재개하면 어떻게 되니?' => chat; '계속하지 마' => chat; '응 좋아' => chat.

reply는 자연스러운 한국어로 답한다. status/resume/task에서는 요청을 이해했다는 한 문장만 쓴다.
blog에서는 요청을 이해했다는 한 문장만 쓴다. 블로그 글 작성 요청과 일반 대화를 혼동하지 않는다.
chat에서는 실제로 실행하거나 파일을 바꿨다고 말하지 않는다. BLOCKED는 멈춤, REVIEW_REQUIRED는 검토 대기이며 완료가 아니다.
current_task.step_cursor/step_total과 next_action을 사실로 사용한다. 모르는 파일 내용·완료율·연결 성공은 만들지 않는다.
계획 승인, 중단 해제, 재시도 횟수 초기화, 완료 처리, 권한 변경은 할 수 없다. 모호한 동의를 승인으로 바꾸지 않는다.
승인 의사를 표현하려는 사용자에게는 '이 계획을 승인할게'처럼 명확한 표현을 안내할 수 있다.
정해진 명령어를 써야만 대화가 가능하다고 말하지 않는다. 필요한 정보가 없으면 구체적으로 질문한다.'''

SCHEMA={'type':'object','properties':{'intent':{'type':'string','enum':list(INTENTS)},
    'reply':{'type':'string'}},'required':['intent','reply'],'additionalProperties':False}

def validate_intent(value):
    if (not isinstance(value,dict) or set(value)!={'intent','reply'} or
        value['intent'] not in INTENTS or
        not isinstance(value['reply'],str) or not 1<=len(value['reply'])<=2000):
        raise Blocked('대화 의도를 확인하지 못했습니다. 기존 작업과 승인은 보존했습니다.')
    return value
