"""One-time (and re-runnable) configuration of the NEXUS COMPANY Discord server.

The layout below is the approved SPRINT 34 structure. Running this twice does
not create duplicates: every category and channel is matched by its exact name
under its intended category first. Existing channels, their messages, roles and
members are never deleted or rewritten; only channels created here receive the
private-overwrite treatment. Categories that are not part of the layout are
removed only when they hold no channels at all.
"""
import argparse
import json
import os
import time
from pathlib import Path

from .state import Blocked

GUILD_NAME = 'NEXUS COMPANY'
CONFIG_SCHEMA = 1

LAYOUT = (
    {'key': 'hq', 'name': '👑 01・경영 총괄실', 'channels': (
        ('대표-업무지시', '매니저가 대표와 부서에 업무를 지시하는 채널입니다. 봇 명령 /업무지시'),
        ('승인요청', '사람의 승인이 필요한 요청만 모입니다. 봇은 승인하지 않습니다. /승인목록'),
        ('실시간-업무현황', '실제 엔진 이벤트로 계산한 업무 단계·담당자 진행 현황입니다. /진행현황'),
        ('최종-결과보고', 'QA를 통과한 결과물의 업무 ID·경로·SHA256·판정을 보고합니다. /결과조회'),
        ('오류-차단보고', '차단·반려·실행 실패의 사유와 필요한 조치를 보고합니다.'),
    )},
    {'key': 'office', 'name': '🏢 02・부서별 사무실', 'channels': (
        ('7f-대표총괄실', 'HQ 총괄 조직의 업무 지시·배분·최종 검토 기록입니다.'),
        ('6f-투자팀', 'T6 투자팀의 분석·리스크 업무와 대화 기록입니다.'),
        ('5f-테스트팀', 'T5 내부 테스트·R&D의 실행 시험 기록입니다.'),
        ('4f-qa팀', 'T4 QA팀의 독립 품질 평가·결함 재현·반려 기록입니다.'),
        ('3f-블로그팀', 'T3 블로그팀의 키워드·조사·원고·SEO 업무 기록입니다.'),
        ('2f-개발팀', 'T2 개발팀의 설계·구현·빌드·유지보수 기록입니다.'),
        ('1f-유튜브팀', 'T1 유튜브팀의 기획·대본·제작·편집 기록입니다.'),
    )},
    {'key': 'collab', 'name': '🤝 03・사내 협업', 'channels': (
        ('부서간-업무협의', '부서 사이 업무 협의와 조율 기록입니다.'),
        ('업무-인계기록', 'org_handoffs 원본 기록만 전달합니다.'),
        ('자기개선-보고', '조직 자기개선 제안과 승인 결과를 기록합니다.'),
    )},
    {'key': 'system', 'name': '🛠️ 04・시스템 관리', 'channels': (
        ('시스템-상태', '보드·엔진·Ollama·Docker·Discord 연결 상태입니다. /시스템상태'),
        ('실행로그', '봇과 엔진의 실제 실행 기록입니다.'),
        ('보안-감사기록', '허용되지 않은 사용자·서버·채널의 명령 시도를 기록합니다.'),
        ('개발-인계문서', '개발 인계 문서 위치와 배포 준비 상태입니다.'),
    )},
)

# Web office board team ids -> Discord department channel name.
TEAM_CHANNEL = {
    'HQ': '7f-대표총괄실',
    'T6': '6f-투자팀',
    'T5': '5f-테스트팀',
    'T4': '4f-qa팀',
    'T3': '3f-블로그팀',
    'T2': '2f-개발팀',
    'T1': '1f-유튜브팀',
}
BOARD_TEAM = {'head': 'HQ', 'blog': 'T3', 'youtube': 'T1', 'dev': 'T2',
              'qa': 'T4', 'invest': 'T6', 'test': 'T5'}

VIEW_CHANNEL = 1 << 10
SEND_MESSAGES = 1 << 11
EMBED_LINKS = 1 << 14
ATTACH_FILES = 1 << 15
READ_MESSAGE_HISTORY = 1 << 16
_PRIVATE_ALLOW = VIEW_CHANNEL | SEND_MESSAGES | EMBED_LINKS | ATTACH_FILES | READ_MESSAGE_HISTORY

CHANNEL_TYPE_TEXT = 0
CHANNEL_TYPE_CATEGORY = 4


def layout_channel_names():
    return [name for block in LAYOUT for name, _topic in block['channels']]


def layout_category_names():
    return [block['name'] for block in LAYOUT]


def _manager_ids(guild, extra=()):
    rows = []
    owner = str(guild.get('owner_id') or '')
    if owner:
        rows.append(owner)
    for value in extra:
        for item in str(value).split(','):
            if item.strip().isdigit():
                rows.append(item.strip())
    for item in (os.environ.get('NEXUS_DISCORD_MANAGER_IDS') or '').split(','):
        if item.strip().isdigit():
            rows.append(item.strip())
    return sorted({row for row in rows if row})


def _private_overwrites(guild_id, bot_id, manager_ids):
    rows = [{'id': str(guild_id), 'type': 0, 'deny': str(VIEW_CHANNEL), 'allow': '0'},
            {'id': str(bot_id), 'type': 1, 'allow': str(_PRIVATE_ALLOW), 'deny': '0'}]
    for user_id in manager_ids:
        if str(user_id) == str(bot_id):
            continue
        rows.append({'id': str(user_id), 'type': 1,
                     'allow': str(_PRIVATE_ALLOW), 'deny': '0'})
    return rows


def backup(rest, guild_id, path, *, logger=None):
    """Store the guild, channel and role lists before any change."""
    target = Path(path)
    payload = {'schema': 1, 'at': time.time(),
               'guild': rest.guild(guild_id),
               'channels': rest.channels(guild_id),
               'roles': rest.roles(guild_id)}
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n',
                      encoding='utf-8')
    if logger:
        logger('백업 저장: ' + str(target))
    return str(target.resolve())


def load_config(path):
    try:
        value = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def save_config(path, config):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(config, ensure_ascii=False, indent=2) + '\n',
                      encoding='utf-8')
    return str(target.resolve())


def channel_map(channels, categories):
    """Name -> {id, category} for the layout channels, from a live channel list."""
    by_id = {str(row['id']): row for row in channels}
    result = {}
    for name in layout_channel_names():
        for row in channels:
            if row.get('type') == CHANNEL_TYPE_TEXT and row.get('name') == name:
                parent = by_id.get(str(row.get('parent_id') or ''))
                key = None
                for block in LAYOUT:
                    if parent and parent.get('name') == block['name']:
                        key = block['key']
                result[name] = {'id': str(row['id']), 'category': key}
                break
    return result


def category_map(channels):
    result = {}
    for block in LAYOUT:
        for row in channels:
            if row.get('type') == CHANNEL_TYPE_CATEGORY and row.get('name') == block['name']:
                result[block['key']] = str(row['id'])
                break
    return result


def provision(rest, guild_id, *, managers=(), config_path=None, apply=True,
              rename=True, logger=None):
    """Create the approved layout; return what was created, kept and removed."""
    log = logger or (lambda message: None)
    guild = rest.guild(guild_id)
    bot = rest.me()
    manager_ids = _manager_ids(guild, managers)
    report = {
        'guild': {'id': str(guild_id), 'before': guild.get('name'),
                  'desired': GUILD_NAME, 'renamed': False},
        'categories': {'created': [], 'kept': [], 'deleted': [], 'kept_children': []},
        'channels': {'created': [], 'kept': [], 'topics_set': []},
        'manager_ids': manager_ids,
        'bot': {'id': str(bot.get('id')), 'name': bot.get('username')},
        'applied': bool(apply),
    }
    if guild.get('name') != GUILD_NAME:
        if apply and rename:
            rest.edit_guild(guild_id, {'name': GUILD_NAME},
                            reason='SPRINT34 NEXUS COMPANY 서버 구성')
            report['guild']['renamed'] = True
            log('서버 이름 변경: ' + GUILD_NAME)
        elif not rename:
            report['guild']['skipped'] = 'rename disabled'

    channels = rest.channels(guild_id)
    categories = category_map(channels)
    for block in LAYOUT:
        if block['key'] in categories:
            report['categories']['kept'].append(block['name'])
            continue
        existing = [row for row in channels
                    if row.get('type') == CHANNEL_TYPE_CATEGORY
                    and row.get('name') == block['name']]
        if existing:
            categories[block['key']] = str(existing[0]['id'])
            report['categories']['kept'].append(block['name'])
            continue
        if not apply:
            report['categories']['created'].append(block['name'])
            continue
        created = rest.create_channel(guild_id, {
            'name': block['name'], 'type': CHANNEL_TYPE_CATEGORY,
            'permission_overwrites': _private_overwrites(guild_id, bot['id'],
                                                         manager_ids)},
            reason='SPRINT34 카테고리 생성')
        categories[block['key']] = str(created['id'])
        report['categories']['created'].append(block['name'])
        log('카테고리 생성: ' + block['name'])

    for block in LAYOUT:
        parent_id = categories.get(block['key'])
        for name, topic in block['channels']:
            existing = [row for row in channels
                        if row.get('type') == CHANNEL_TYPE_TEXT
                        and row.get('name') == name
                        and str(row.get('parent_id') or '') == str(parent_id or '')]
            if existing:
                report['channels']['kept'].append(name)
                current = existing[0]
                if apply and not (current.get('topic') or '').strip():
                    rest.edit_channel(current['id'], {'topic': topic},
                                      reason='SPRINT34 채널 설명')
                    report['channels']['topics_set'].append(name)
                continue
            if not apply:
                report['channels']['created'].append(name)
                continue
            created = rest.create_channel(guild_id, {
                'name': name, 'type': CHANNEL_TYPE_TEXT, 'parent_id': parent_id,
                'topic': topic,
                'permission_overwrites': _private_overwrites(
                    guild_id, bot['id'], manager_ids)},
                reason='SPRINT34 채널 생성')
            report['channels']['created'].append(name)
            log('채널 생성: ' + name)
            channels = rest.channels(guild_id)

    # Empty categories that are not part of the approved layout are cleaned up;
    # a category that still holds any channel is kept untouched.
    channels = rest.channels(guild_id)
    keep = set(layout_category_names())
    for row in channels:
        if row.get('type') != CHANNEL_TYPE_CATEGORY or row.get('name') in keep:
            continue
        children = [item for item in channels
                    if str(item.get('parent_id') or '') == str(row['id'])]
        if children:
            report['categories']['kept_children'].append(row.get('name'))
            continue
        if apply:
            rest.delete_channel(row['id'], reason='SPRINT34 빈 카테고리 정리')
            report['categories']['deleted'].append(row.get('name'))
            log('빈 카테고리 정리: ' + str(row.get('name')))
        else:
            report['categories']['deleted'].append(row.get('name') + ' (예정)')

    if not apply:
        return report
    channels = rest.channels(guild_id)
    config = {
        'schema': CONFIG_SCHEMA,
        'guild_id': str(guild_id),
        'guild_name': GUILD_NAME,
        'bot_id': str(bot.get('id')),
        'bot_name': bot.get('username'),
        'manager_ids': manager_ids,
        'categories': category_map(channels),
        'channels': channel_map(channels, category_map(channels)),
        'updated_at': time.time(),
    }
    if config_path:
        report['config'] = save_config(config_path, config)
    report['config_data'] = config
    return report


def command_specs():
    """The nine approved slash commands, registered per guild."""
    def text(name, description, options=None):
        row = {'name': name, 'description': description,
               'type': 1, 'options': options or []}
        return row

    def option(name, description, kind=3, required=False, choices=None):
        row = {'name': name, 'description': description, 'type': kind,
               'required': bool(required)}
        if choices:
            row['choices'] = [{'name': label, 'value': value}
                              for label, value in choices]
        return row

    teams = [('대표/총괄', 'head'), ('블로그팀', 'blog'), ('유튜브팀', 'youtube'),
             ('개발팀', 'dev'), ('QA팀', 'qa'), ('투자팀', 'invest')]
    priorities = [('높음', '높음'), ('보통', '보통'), ('낮음', '낮음')]
    return [
        text('업무지시', '대표에게 업무를 지시합니다 (실제 보드 업무로 접수)',
             [option('team', '담당 팀', 3, True, teams),
              option('title', '업무 제목', 3, True),
              option('detail', '업무 설명', 3, False),
              option('priority', '우선순위', 3, False, priorities)]),
        text('업무조회', '업무 상태·단계·결과물을 조회합니다',
             [option('id', '업무 번호 (생략 시 전체 요약)', 4, False)]),
        text('진행현황', '대기·진행·검수·차단·완료 현황과 대기 순번'),
        text('직원조회', '37명 조직의 실제 담당 업무와 상태',
             [option('query', '직원 ID·역할·팀 (예: T3-3, 블로그)', 3, False)]),
        text('승인목록', '사람 승인 대기 목록'),
        text('승인', '승인 ID와 업무 번호가 일치할 때만 승인합니다',
             [option('approval', '승인 ID', 3, True),
              option('task', '업무 번호', 4, True)]),
        text('반려', '승인 요청을 사유와 함께 반려합니다',
             [option('approval', '승인 ID', 3, True),
              option('reason', '반려 사유', 3, True)]),
        text('결과조회', '결과 파일 경로·SHA256·QA 판정 (읽기 전용)',
             [option('id', '업무 번호', 4, True)]),
        text('시스템상태', '보드·엔진·Ollama·Docker·Discord 연결 상태'),
    ]


def register_commands(rest, application_id, guild_id):
    return rest.register_commands(application_id, guild_id, command_specs())


def run_setup(config_path, *, apply=False, rename=True, managers=(),
              backup_path='docs/evidence/sprint34/discord-before.json'):
    from .discord_rest import Rest

    rest = Rest()
    config = load_config(config_path) or {}
    guild_id = (os.environ.get('NEXUS_DISCORD_GUILD')
                or config.get('guild_id'))
    if not guild_id:
        guilds = rest.request('GET', '/users/@me/guilds') or []
        if len(guilds) != 1:
            raise Blocked('대상 Discord 서버를 지정할 수 없습니다: '
                          'NEXUS_DISCORD_GUILD 또는 설정의 guild_id가 필요합니다')
        guild_id = str(guilds[0]['id'])
    if apply and backup_path and not Path(backup_path).exists():
        backup(rest, guild_id, backup_path, logger=print)
    report = provision(rest, guild_id, managers=managers,
                       config_path=config_path, apply=apply, rename=rename,
                       logger=print)
    if apply:
        app = rest.application()
        register_commands(rest, app['id'], guild_id)
        report['commands'] = [row['name'] for row in command_specs()]
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description='NEXUS COMPANY Discord 서버 구성')
    parser.add_argument('--config', default='config/discord.json')
    parser.add_argument('--apply', action='store_true', help='실제로 변경합니다')
    parser.add_argument('--no-rename', action='store_true')
    parser.add_argument('--manager', action='append', default=[],
                        help='추가 매니저 사용자 ID')
    args = parser.parse_args(argv)
    report = run_setup(args.config, apply=args.apply,
                       rename=not args.no_rename, managers=args.manager)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
