"""Local human CLI; the separate control API is never a model-accessible tool."""
import argparse
import getpass
import json
import sys
from pathlib import Path

from .broker import Broker
from .engine import Engine
from .coordinator import Coordinator
from .models import Router
from .state import Store, Blocked, canonical
from .installation import ROOT, defaults


def main(argv=None):
    parser = argparse.ArgumentParser(description='NEXUS AI — 무료·제한 권한 PHASE 1')
    paths = defaults()
    parser.add_argument('--state', default=paths['state'])
    parser.add_argument('--workspace', default=paths['workspace'])
    parser.add_argument('--skill', action='append', help='스킬 ID, 최대 2개; none은 지침 비활성화')
    parser.add_argument('--config', help='사람이 관리하는 JSON 설정')
    parser.add_argument('--allow-cloud', action='store_true', help='이 작업의 목표/변경/검증 근거 NVIDIA 전송 승인')
    parser.add_argument('--allow-codex', action='store_true', help='선택 질문을 Codex에 전송하고 구독 포함 한도 사용')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('run').add_argument('goal')
    sub.add_parser('resume').add_argument('id')
    sub.add_parser('status').add_argument('id', nargs='?')
    sub.add_parser('rollback').add_argument('id')
    sub.add_parser('approve').add_argument('id')
    sub.add_parser('approvals')
    sub.add_parser('stop')
    sub.add_parser('clear-stop')
    sub.add_parser('credential-set')
    sub.add_parser('doctor')
    sub.add_parser('env-report')
    deploy_plan = sub.add_parser('deploy-plan')
    deploy_plan.add_argument('--include', action='append', default=[])
    deploy_apply = sub.add_parser('deploy-apply')
    deploy_apply.add_argument('--include', action='append', default=[])
    deploy_apply.add_argument('--confirm', default=None,
                              help='배포할 버전: 사람이 확인한 값과 같아야 실행')
    deploy_rollback = sub.add_parser('deploy-rollback')
    deploy_rollback.add_argument('--confirm', default=None)
    deploy_rollback.add_argument('--version', default=None)
    sub.add_parser('deploy-status')
    sub.add_parser('deploy-recover')
    backup_create = sub.add_parser('backup-create')
    backup_create.add_argument('--label', default='manual')
    backup_create.add_argument('--no-results', action='store_true')
    backup_create.add_argument('--protected', action='store_true',
                               help='보관 정책에서 삭제하지 않는 백업으로 표시')
    backup_create.add_argument('--max-bytes', type=int, default=None)
    sub.add_parser('backup-list')
    backup_verify = sub.add_parser('backup-verify')
    backup_verify.add_argument('name')
    backup_restore = sub.add_parser('backup-restore')
    backup_restore.add_argument('name')
    backup_restore.add_argument('--target', required=True)
    backup_restore.add_argument('--overwrite', action='store_true')
    backup_prune = sub.add_parser('backup-prune')
    backup_prune.add_argument('--apply', action='store_true')
    backup_prune.add_argument('--confirm', action='store_true')
    backup_prune.add_argument('--environment', default=None)
    infra_status = sub.add_parser('infra-status')
    infra_status.add_argument('--report', default=None)
    infra_status.add_argument('--ttl', type=float, default=300.0)
    failover_status = sub.add_parser('failover-status')
    failover_status.add_argument('--kind', default='project')
    sub.add_parser('codex-status')
    sub.add_parser('skills')
    sub.add_parser('ask-codex').add_argument('question')
    sub.add_parser('skill-register').add_argument('file')
    sub.add_parser('skill-rollback').add_argument('id')
    sub.add_parser('skill-run').add_argument('id')
    sub.add_parser('memory-list')
    memory = sub.add_parser('memory-set')
    memory.add_argument('category', choices=['profile', 'feedback'])
    memory.add_argument('name')
    memory.add_argument('value')
    sub.add_parser('desktop-status')
    sub.add_parser('compute-status')
    compute_explain = sub.add_parser('compute-explain')
    compute_explain.add_argument('kind')
    sub.add_parser('org-status')
    sub.add_parser('office-snapshot')
    discord_setup = sub.add_parser('discord-setup',
                                   help='NEXUS COMPANY Discord 서버 구성(기본 미리보기)')
    discord_setup.add_argument('--config', default='config/discord.json')
    discord_setup.add_argument('--apply', action='store_true', help='실제로 변경합니다')
    discord_setup.add_argument('--no-rename', action='store_true')
    discord_setup.add_argument('--manager', action='append', default=[])
    discord_bot = sub.add_parser('discord-bot', help='NEXUS 대표 봇 실행 (Gateway)')
    discord_bot.add_argument('--config', default='config/discord.json')
    discord_bot.add_argument('--board', default=None)
    discord_bot.add_argument('--state', default=None)
    discord_bot.add_argument('--workspace', default=None)
    discord_bot.add_argument('--status', action='store_true')
    sub.add_parser('discord-status', help='저장된 Discord 설정·연결 상태')
    sub.add_parser('autonomous-status')
    blog_run = sub.add_parser('blog-run')
    blog_run.add_argument('--project', required=True)
    blog_run.add_argument('--task', required=True)
    blog_run.add_argument('--keyword', required=True)
    blog_run.add_argument('--sources', required=True, help='출처 JSON 목록 파일')
    blog_run.add_argument('--platform', default='blog')
    blog_topic = sub.add_parser('blog-topic-run')
    blog_topic.add_argument('--project', required=True)
    blog_topic.add_argument('--task', required=True)
    blog_topic.add_argument('--topic', required=True)
    blog_topic.add_argument('--platform', default='blog')
    blog_topic.add_argument('--max-sources', type=int, default=5)
    blog_topic.add_argument('--queries', default=None, help='쉼표로 구분한 검색어(생략 시 AI가 선정)')
    blog_topic.add_argument('--model', default=None)
    blog_topic.add_argument('--review-model', default=None)
    backlog_plan = sub.add_parser('backlog-plan')
    backlog_plan.add_argument('file', help='완료 조건이 있는 작업 계획 JSON')
    sub.add_parser('backlog-status')
    backlog_next = sub.add_parser('backlog-next')
    backlog_next.add_argument('--agent', default=None)
    backlog_claim = sub.add_parser('backlog-claim')
    backlog_claim.add_argument('id')
    backlog_claim.add_argument('--agent', required=True)
    backlog_claim.add_argument('--ttl', type=int, default=900)
    backlog_claim_next = sub.add_parser('backlog-claim-next')
    backlog_claim_next.add_argument('--agent', required=True)
    backlog_claim_next.add_argument('--ttl', type=int, default=900)
    backlog_submit = sub.add_parser('backlog-submit')
    backlog_submit.add_argument('id')
    backlog_submit.add_argument('--agent', required=True)
    backlog_review = sub.add_parser('backlog-review-request')
    backlog_review.add_argument('id')
    backlog_review.add_argument('--agent', required=True)
    backlog_verify = sub.add_parser('backlog-verify')
    backlog_verify.add_argument('id')
    backlog_verify.add_argument('--reviewer', required=True)
    backlog_verify.add_argument('--evidence', required=True, help='검증 증거 JSON 경로')
    backlog_complete = sub.add_parser('backlog-complete')
    backlog_complete.add_argument('id')
    backlog_reject = sub.add_parser('backlog-reject')
    backlog_reject.add_argument('id')
    backlog_reject.add_argument('--reason', required=True)
    backlog_block = sub.add_parser('backlog-block')
    backlog_block.add_argument('id')
    backlog_block.add_argument('--reason', required=True)
    backlog_unblock = sub.add_parser('backlog-unblock')
    backlog_unblock.add_argument('id')
    backlog_work = sub.add_parser('backlog-work')
    backlog_work.add_argument('--agent', default='worker')
    backlog_work.add_argument('--reviewer', default='qa')
    backlog_work.add_argument('--limit', type=int, default=None)
    backlog_work.add_argument('--ttl', type=int, default=900)
    sub.add_parser('backlog-handlers')
    deliver_run = sub.add_parser('deliver')
    deliver_run.add_argument('--slug', required=True)
    deliver_run.add_argument('--kind', required=True,
                             choices=('web-app', 'cli-app', 'paper-plugin'))
    deliver_run.add_argument('--request', required=True)
    deliver_run.add_argument('--max-attempts', type=int, default=3)
    deliver_run.add_argument('--worker', default='T2-1')
    deliver_run.add_argument('--reviewer', default='T4-1')
    deliver_run.add_argument('--review-model', default=None)
    deliver_run.add_argument('--resume', action='store_true',
                             help='이미 생성된 프로젝트 파일에서 빌드/수리를 재개')
    adopt = sub.add_parser('adopt-delivery')
    adopt.add_argument('--id', required=True, help='기존 엔진 작업 ID')
    adopt.add_argument('--report', required=True)
    adopt.add_argument('--zip', required=True)
    adopt.add_argument('--expect-sha256', default=None)
    revision = sub.add_parser('attach-revision')
    revision.add_argument('--id', required=True, help='기존 엔진 작업 ID')
    revision.add_argument('--file', action='append', default=[],
                          help='이름=작업 폴더 기준 상대 경로')
    revision.add_argument('--qa', required=True, help='품질 검사 JSON 파일')
    revision.add_argument('--label', default='')
    revision.add_argument('--note', default='')
    ops_cost = sub.add_parser('ops-cost')
    ops_cost.add_argument('--project', required=True)
    ops_productivity = sub.add_parser('ops-productivity')
    ops_productivity.add_argument('--team', required=True)
    client_add = sub.add_parser('client-add')
    client_add.add_argument('--title', required=True)
    client_add.add_argument('--scope', required=True)
    client_add.add_argument('--priority', type=int, default=5)
    client_add.add_argument('--requirement', action='append', default=[])
    client_add.add_argument('--artifact', default=None)
    sub.add_parser('client-list')
    client_update = sub.add_parser('client-update')
    client_update.add_argument('--id', required=True)
    client_update.add_argument('--status', default=None,
                               choices=('OPEN', 'IN_PROGRESS', 'READY',
                                        'DELIVERED', 'CANCELLED'))
    client_update.add_argument('--artifact', default=None)
    ledger_add = sub.add_parser('ledger-add')
    ledger_add.add_argument('--project', required=True)
    ledger_add.add_argument('--kind', required=True, choices=('income', 'expense'))
    ledger_add.add_argument('--category', required=True)
    ledger_add.add_argument('--amount', required=True, type=float)
    ledger_add.add_argument('--currency', default='KRW')
    ledger_add.add_argument('--source', default='manual')
    ledger_add.add_argument('--note', default='')
    ledger_add.add_argument('--corrects', default=None)
    ledger_report = sub.add_parser('ledger-report')
    ledger_report.add_argument('--project', default=None)
    ledger_report.add_argument('--since', type=float, default=None)
    ledger_report.add_argument('--until', type=float, default=None)
    research_add = sub.add_parser('research-add')
    research_add.add_argument('--symbol', required=True)
    research_add.add_argument('--title', required=True)
    research_add.add_argument('--source-url', required=True)
    research_add.add_argument('--hypothesis', required=True)
    research_add.add_argument('--risk', action='append', default=[])
    research_list = sub.add_parser('research-list')
    research_list.add_argument('--symbol', default=None)
    paper_account = sub.add_parser('paper-account')
    paper_account.add_argument('--initial-cash', type=float, default=1_000_000)
    paper_order = sub.add_parser('paper-order')
    paper_order.add_argument('--symbol', required=True)
    paper_order.add_argument('--side', required=True, choices=('buy', 'sell'))
    paper_order.add_argument('--quantity', required=True, type=float)
    paper_order.add_argument('--price', required=True, type=float)
    paper_order.add_argument('--fee-pct', type=float, default=0.10)
    paper_order.add_argument('--slippage-pct', type=float, default=0.05)
    sub.add_parser('paper-report')
    schedule_add = sub.add_parser('schedule-add')
    schedule_add.add_argument('--channel', required=True,
                              choices=('blog', 'youtube'))
    schedule_add.add_argument('--title', required=True)
    schedule_add.add_argument('--topic', required=True)
    schedule_add.add_argument('--due', required=True, type=float)
    schedule_add.add_argument('--shorts', action='store_true')
    schedule_add.add_argument('--detail', default='')
    schedule_list = sub.add_parser('schedule-list')
    schedule_list.add_argument('--channel', default=None)
    schedule_list.add_argument('--due-before', type=float, default=None)
    schedule_update = sub.add_parser('schedule-update')
    schedule_update.add_argument('--id', required=True)
    schedule_update.add_argument('--status', required=True,
                                 choices=('PLANNED', 'DRAFT', 'REVIEW', 'READY'))
    growth_status = sub.add_parser('blog-growth-status')
    growth_evaluate = sub.add_parser('blog-growth-evaluate')
    growth_evaluate.add_argument('--task', required=True)
    growth_evaluate.add_argument('--dossier', required=True, help='보관된 자료집 JSON(상대 경로)')
    growth_evaluate.add_argument('--validation-dossier', default=None,
                                 help='후속 검증용 별도 자료집 JSON(상대 경로)')
    growth_evaluate.add_argument('--model', default=None)
    growth_evaluate.add_argument('--min-gain', type=float, default=5.0)
    editor_fill = sub.add_parser('blog-editor-fill')
    editor_fill.add_argument('--project', required=True)
    editor_fill.add_argument('--task', required=True)
    editor_fill.add_argument('--draft', required=True, help='게시 초안 JSON 경로(상대)')
    editor_fill.add_argument('--approval', default=None,
                             help='외부 사이트 입력에 필요한 사람 승인 ID')
    editor_publish = sub.add_parser('blog-editor-publish')
    editor_publish.add_argument('--project', required=True)
    editor_publish.add_argument('--task', required=True)
    editor_publish.add_argument('--draft', required=True, help='게시 초안 JSON 경로(상대)')
    editor_publish.add_argument('--approval', required=True, help='사람이 승인한 승인 ID')
    editor_request = sub.add_parser('blog-editor-request-fill')
    editor_request.add_argument('--project', required=True)
    editor_request.add_argument('--task', required=True)
    editor_request.add_argument('--draft', required=True, help='게시 초안 JSON 경로(상대)')
    editor_recover = sub.add_parser('blog-editor-recover')
    editor_recover.add_argument('--intent', default=None,
                                help='결과 미확인 게시 의도 ID (생략 시 중단된 의도 전체 복구)')
    invest_run = sub.add_parser('invest-run')
    invest_run.add_argument('--project', required=True)
    invest_run.add_argument('--task', required=True)
    invest_run.add_argument('--request', required=True, help='자연어 투자 분석 요청')
    invest_run.add_argument('--local-rows', default=None,
                            help='승인된 로컬 시세 JSON(공급자 불가 시 계산 검증용)')
    studio_run = sub.add_parser('youtube-studio-run')
    studio_run.add_argument('--project', required=True)
    studio_run.add_argument('--task', required=True)
    studio_run.add_argument('--topic', required=True)
    studio_run.add_argument('--seconds', type=int, default=None, help='목표 길이(20~600초)')
    studio_run.add_argument('--aspect', default='16:9', choices=('16:9', '9:16'),
                            help='영상 비율(쇼츠는 9:16)')
    studio_run.add_argument('--max-sources', type=int, default=4)
    studio_run.add_argument('--model', default=None)
    content_run = sub.add_parser('youtube-content-run')
    content_run.add_argument('--project', required=True)
    content_run.add_argument('--task', required=True)
    content_run.add_argument('--topic', required=True)
    content_run.add_argument('--contract', default='long', choices=('long', 'shorts'),
                             help='일반 영상(long) 또는 쇼츠(shorts) 계약')
    content_run.add_argument('--seconds', type=int, default=None)
    content_run.add_argument('--sources', default=None,
                             help='출처 JSON 목록 파일(없으면 실제 공개 웹 조사)')
    content_run.add_argument('--assets', default=None,
                             help='장면 번호→파일 경로 JSON(화면 녹화/사용자 자료)')
    content_run.add_argument('--music', default=None, help='작업 폴더 안의 배경음 파일')
    content_run.add_argument('--model', default=None)
    content_run.add_argument('--reviewer-model', default=None)
    content_run.add_argument('--qa-rounds', type=int, default=2)
    youtube_run = sub.add_parser('youtube-run')
    youtube_run.add_argument('--project', required=True)
    youtube_run.add_argument('--task', required=True)
    youtube_run.add_argument('--topic', required=True)
    youtube_run.add_argument('--sources', required=True, help='출처 JSON 목록 파일')
    youtube_run.add_argument('--scene-seconds', type=int, default=None)
    org_verify = sub.add_parser('org-verify')
    org_verify.add_argument('project')
    org_verify.add_argument('task')
    org_verify.add_argument('--ref', action='append', required=True)
    org_verify.add_argument('--test-evidence', required=True)
    org_verify.add_argument('--qa-evidence', required=True)
    org_propose = sub.add_parser('org-growth-propose')
    org_propose.add_argument('--team', required=True)
    org_propose.add_argument('--agent', required=True)
    org_propose.add_argument('--kind', required=True)
    org_propose.add_argument('--name', required=True)
    org_propose.add_argument('--content', required=True)
    org_propose.add_argument('--source', required=True)
    org_review = sub.add_parser('org-growth-review')
    org_review.add_argument('version_id', type=int)
    decision = org_review.add_mutually_exclusive_group(required=True)
    decision.add_argument('--approve', action='store_true')
    decision.add_argument('--reject', action='store_true')
    org_review.add_argument('--evidence', required=True)
    org_restore = sub.add_parser('org-growth-restore')
    org_restore.add_argument('version_id', type=int)
    org_restore.add_argument('--evidence', required=True)
    for name in ('project-accept-plan', 'project-accept-result'):
        accept = sub.add_parser(name)
        accept.add_argument('id')
        accept.add_argument('hash')
    args = parser.parse_args(argv)
    if args.command == 'skills':
        from .guidance import catalog
        return catalog(), 0
    if args.command == 'credential-set':
        from .credentials import save_key
        if not sys.stdin.isatty():
            raise Blocked('키 저장은 사용자 대화형 터미널에서만 가능합니다')
        save_key(getpass.getpass('NVIDIA API key (화면/로그에 표시되지 않음): '))
        return {'stored': 'Windows Credential Manager'}, 0
    if args.command == 'doctor':
        from .doctor import inspect
        return inspect(), 0
    if args.command == 'env-report':
        from .platform_support import environment
        return environment(args.state, args.workspace), 0
    if args.command.startswith('deploy-'):
        from .deploy import Deploy
        tool = Deploy(ROOT)
        if args.command == 'deploy-plan':
            return tool.apply(include=args.include or None), 0
        if args.command == 'deploy-apply':
            return tool.apply(confirm=args.confirm,
                              include=args.include or None), 0
        if args.command == 'deploy-rollback':
            return tool.rollback(confirm=args.confirm, version=args.version), 0
        if args.command == 'deploy-recover':
            return tool.recover(), 0
        return tool.status(), 0
    if args.command.startswith('backup-'):
        from .backup import Backup
        kwargs = {'max_bytes': args.max_bytes} if getattr(args, 'max_bytes', None) else {}
        tool = Backup(ROOT, **kwargs)
        if args.command == 'backup-create':
            return tool.create(args.label,
                               include_results=not args.no_results,
                               protected=args.protected), 0
        if args.command == 'backup-list':
            return {'backups': tool.list(), 'used_bytes': tool.used_bytes(),
                    'root': str(tool.root_dir)}, 0
        if args.command == 'backup-verify':
            return tool.verify(args.name), 0
        if args.command == 'backup-restore':
            return tool.restore(args.name, args.target,
                                overwrite=args.overwrite), 0
        return tool.prune(apply=args.apply, confirm=args.confirm,
                          environment=args.environment), 0
    if args.command == 'infra-status':
        from .infra_monitor import Monitor
        monitor = Monitor(args.report, ttl=args.ttl,
                          state_path=Path(args.state) / 'infra-monitor.json')
        return monitor.poll(), 0
    if args.command == 'failover-status':
        from .compute import ComputeManager
        from .failover import Failover
        path = Path(args.config or 'config/desktop.example.json')
        config = json.loads(path.read_text(encoding='utf-8-sig'))
        manager = ComputeManager.from_config(config) or ComputeManager()
        manager.refresh(force=True)
        toolkit = Failover(manager, policy=manager.config.get('failover'))
        return {'gpu': toolkit.gpu_state(),
                'cpu_available': toolkit.cpu_available(),
                'decision': toolkit.decide(args.kind),
                'status': manager.status()}, 0
    if args.command == 'desktop-status':
        from .desktop import desktop_status
        return desktop_status(), 0
    if args.command in ('compute-status', 'compute-explain'):
        from .compute import ComputeManager
        path = Path(args.config or 'config/desktop.example.json')
        config = json.loads(path.read_text(encoding='utf-8-sig'))
        manager = ComputeManager.from_config(config) or ComputeManager()
        if args.command == 'compute-explain':
            return manager.explain(args.kind), 0
        manager.refresh()
        return manager.status(), 0
    store = Store(args.state)
    try:
        if args.command.startswith('backlog-'):
            from .backlog import Backlog
            queue = Backlog(store)
            if args.command == 'backlog-plan':
                with store.lock():
                    return queue.load_plan(args.file), 0
            if args.command == 'backlog-status':
                return queue.progress(), 0
            if args.command == 'backlog-handlers':
                from .backlog_handlers import default_handlers
                return {'handlers': sorted(default_handlers())}, 0
            if args.command == 'backlog-next':
                return queue.next_ready() or {'ready': None}, 0
            if args.command == 'backlog-claim':
                return queue.claim(args.id, args.agent, ttl=args.ttl), 0
            if args.command == 'backlog-claim-next':
                return queue.claim_next(args.agent, ttl=args.ttl) or {'ready': None}, 0
            if args.command == 'backlog-submit':
                return queue.submit(args.id, args.agent), 0
            if args.command == 'backlog-review-request':
                return queue.request_review(args.id, args.agent), 0
            if args.command == 'backlog-verify':
                with store.lock():
                    evidence = json.loads(Path(args.evidence).read_text(encoding='utf-8-sig'))
                    return queue.verify(args.id, evidence, reviewer=args.reviewer), 0
            if args.command == 'backlog-complete':
                return queue.complete(args.id), 0
            if args.command == 'backlog-reject':
                return queue.reject(args.id, args.reason), 0
            if args.command == 'backlog-block':
                return queue.block(args.id, args.reason), 0
            if args.command == 'backlog-unblock':
                return queue.unblock(args.id), 0
            if args.command == 'backlog-work':
                from .backlog_handlers import default_handlers
                from .backlog_worker import BacklogWorker
                # The CLI registers the real execution handlers; a check that
                # names one is executed here, not only inside unit tests.
                worker = BacklogWorker(store, agent=args.agent,
                                        reviewer=args.reviewer, ttl=args.ttl,
                                        handlers=default_handlers())
                return worker.run(args.limit), 0
        if args.command == 'deliver':
            from .delivery import develop
            work = Path(args.workspace)
            work.mkdir(parents=True, exist_ok=True)
            with store.lock():
                report = develop(
                    store, slug=args.slug, kind=args.kind,
                    request=args.request, workspace=str(work),
                    worker=args.worker, reviewer=args.reviewer,
                    max_attempts=args.max_attempts,
                    review_model=args.review_model, resume=args.resume)
            return {'status': report['status'],
                    'slug': report['slug'], 'kind': report['kind'],
                    'target': report['target'],
                    'artifact': report['artifact'],
                    'report': report['report'],
                    'attempts': len(report['attempts']),
                    'model_calls': report['model_stats']['calls'],
                    'qa_approved': bool((report.get('qa') or {}).get('approved')),
                    'files': sorted(report['files'])}, 0
        if args.command == 'adopt-delivery':
            from .results import adopt_delivery
            with store.lock():
                return adopt_delivery(
                    store, args.id, report_path=args.report,
                    archive_path=args.zip,
                    expected_sha256=args.expect_sha256), 0
        if args.command == 'attach-revision':
            from .results import attach_revision
            pairs = {}
            for item in args.file:
                name, sep, relative = item.partition('=')
                if not sep or not name or not relative:
                    raise Blocked('--file은 이름=경로 형식이어야 합니다')
                pairs[name] = relative
            qa = json.loads(Path(args.qa).read_text(encoding='utf-8-sig'))
            with store.lock():
                return attach_revision(store, args.id, files=pairs, qa=qa,
                                       label=args.label, note=args.note), 0
        if args.command.startswith('ops-') or args.command.startswith('client-') \
                or args.command.startswith('ledger-') \
                or args.command.startswith('research-') \
                or args.command.startswith('paper-') \
                or args.command.startswith('schedule-'):
            from . import operations
            operations.ensure_schema(store)
            if args.command == 'ops-cost':
                return operations.project_cost(store, args.project), 0
            if args.command == 'ops-productivity':
                return operations.team_productivity(store, args.team), 0
            if args.command == 'client-add':
                return operations.add_client(
                    store, title=args.title, scope=args.scope,
                    priority=args.priority, requirements=args.requirement,
                    artifact=args.artifact), 0
            if args.command == 'client-list':
                return operations.list_clients(store), 0
            if args.command == 'client-update':
                return operations.update_client(
                    store, args.id, status=args.status,
                    artifact=args.artifact), 0
            if args.command == 'ledger-add':
                return operations.add_ledger(
                    store, project=args.project, kind=args.kind,
                    category=args.category, amount=args.amount,
                    currency=args.currency, source=args.source,
                    note=args.note, corrects=args.corrects), 0
            if args.command == 'ledger-report':
                return operations.ledger_report(
                    store, project=args.project, since=args.since,
                    until=args.until), 0
            if args.command == 'research-add':
                return operations.add_research(
                    store, symbol=args.symbol, title=args.title,
                    source_url=args.source_url,
                    hypothesis=args.hypothesis, risks=args.risk), 0
            if args.command == 'research-list':
                return operations.list_research(store, symbol=args.symbol), 0
            if args.command == 'paper-account':
                return operations.paper_account(
                    store, initial_cash=args.initial_cash), 0
            if args.command == 'paper-order':
                return operations.paper_order(
                    store, symbol=args.symbol, side=args.side,
                    quantity=args.quantity, price=args.price,
                    fee_pct=args.fee_pct,
                    slippage_pct=args.slippage_pct), 0
            if args.command == 'paper-report':
                return operations.paper_report(store), 0
            if args.command == 'schedule-add':
                return operations.add_schedule(
                    store, channel=args.channel, title=args.title,
                    topic=args.topic, due_at=args.due,
                    shorts=args.shorts, detail=args.detail), 0
            if args.command == 'schedule-list':
                return operations.list_schedule(
                    store, channel=args.channel,
                    due_before=args.due_before), 0
            if args.command == 'schedule-update':
                return operations.update_schedule(
                    store, args.id, status=args.status), 0
        if args.command == 'discord-setup':
            from .discord_setup import run_setup
            return run_setup(args.config, apply=args.apply,
                             rename=not args.no_rename,
                             managers=args.manager), 0
        if args.command == 'discord-bot':
            from .discord_bot import run_bot, status
            if args.status:
                return status(args.config), 0
            return run_bot(config_path=args.config, board_path=args.board,
                           state_dir=args.state, workspace=args.workspace), 0
        if args.command == 'discord-status':
            from .discord_bot import status
            return status('config/discord.json'), 0
        if args.command == 'office-snapshot':
            from .office_data import snapshot
            return snapshot(store), 0
        if args.command == 'org-status':
            from .organization import org_snapshot
            return org_snapshot(store), 0
        if args.command == 'autonomous-status':
            from .autonomous import autonomous_status
            return autonomous_status(store), 0
        if args.command == 'blog-run':
            from .business import run_blog_workflow
            try:
                sources = json.loads(Path(args.sources).read_text(encoding='utf-8-sig'))
            except (OSError, ValueError) as exc:
                raise Blocked('출처 JSON 파일을 읽을 수 없습니다') from exc
            work = Path(args.workspace)
            work.mkdir(parents=True, exist_ok=True)
            with store.lock():
                result = run_blog_workflow(
                    store, project_id=args.project, task_id=args.task,
                    keyword=args.keyword, sources=sources,
                    workspace_root=work, platform=args.platform)
            return {'status': result['status'],
                    'publish_started': result['publish_started'],
                    'requires_human_approval': result['requires_human_approval'],
                    'manuscript': {k: result['manuscript'][k] for k in
                                   ('slug', 'title', 'word_count', 'keyword_density_pct')},
                    'artifact': result['artifact'],
                    'publish_draft': {k: result['publish_draft'][k] for k in
                                      ('json_path', 'preview_path', 'json_sha256',
                                       'preview_sha256', 'status')},
                    'browser_preflight': {k: result['browser_preflight'][k] for k in
                                          ('publish_disabled', 'publish_clicked',
                                           'preview_length', 'screenshot', 'scope')},
                    'qa_review': {k: result['qa_review'][k] for k in
                                  ('words', 'citations', 'source_count', 'sha256')},
                    'handoffs': [(row['from_team'], row['to_team'], row['status'])
                                 for row in result['handoffs'].values() if isinstance(row, dict)],
                    'growth': {k: result['growth'][k] for k in
                               ('status', 'team_id', 'agent_id', 'version')}}, 0
        if args.command == 'blog-topic-run':
            from .blog_live import run_blog_topic_workflow
            work = Path(args.workspace)
            work.mkdir(parents=True, exist_ok=True)
            queries = [q.strip() for q in args.queries.split(',') if q.strip()] if args.queries else None
            with store.lock():
                result = run_blog_topic_workflow(
                    store, project_id=args.project, task_id=args.task,
                    topic=args.topic, workspace_root=work, platform=args.platform,
                    model=args.model, review_model=args.review_model,
                    queries=queries, max_sources=args.max_sources)
            return {'status': result['status'],
                    'origin': result['dossier']['origin'],
                    'search': result['dossier']['search'],
                    'publish_started': result['publish_started'],
                    'requires_human_approval': result['requires_human_approval'],
                    'manuscript': {k: result['manuscript'][k] for k in
                                   ('slug', 'title', 'word_count', 'keyword_density_pct')},
                    'generation': result['manuscript']['generation'],
                    'artifact': result['artifact'],
                    'publish_draft': {k: result['publish_draft'][k] for k in
                                      ('json_path', 'preview_path', 'json_sha256',
                                       'preview_sha256', 'status')},
                    'browser_preflight': ({k: result['browser_preflight'][k] for k in
                                           ('publish_disabled', 'publish_clicked',
                                            'preview_length', 'screenshot', 'scope')}
                                          if result['browser_preflight'] else None),
                    'qa_review': {k: result['qa_review'][k] for k in
                                  ('words', 'citations', 'source_count', 'sha256',
                                   'verified_quotes', 'review_model')},
                    'handoffs': [(row['from_team'], row['to_team'], row['status'])
                                 for row in result['handoffs'].values() if isinstance(row, dict)],
                    'growth': {k: result['growth'][k] for k in
                               ('status', 'team_id', 'agent_id', 'version')}}, 0
        if args.command == 'blog-growth-status':
            from .blog_growth import status as blog_growth_status
            return blog_growth_status(store), 0
        if args.command == 'blog-growth-evaluate':
            from .blog_growth import evaluate_from_task
            work = Path(args.workspace)
            work.mkdir(parents=True, exist_ok=True)
            result = evaluate_from_task(
                store, task_id=args.task, workspace_root=work,
                dossier_path=args.dossier,
                validation_path=args.validation_dossier,
                model=args.model, min_gain=args.min_gain)
            return {'status': result['status'],
                    'codes': result['proposal']['codes'],
                    'validation_dossier': result.get('validation_dossier'),
                    'baseline': (result.get('experiment') or {}).get('baseline'),
                    'candidate': (result.get('experiment') or {}).get('candidate'),
                    'reasons': (result.get('experiment') or {}).get('reasons'),
                    'version_id': (result.get('experiment') or {}).get('version_id'),
                    'qa': ((result.get('experiment') or {}).get('qa') or {}).get('evidence')}, 0
        if args.command == 'blog-editor-fill':
            from .blog_editor import fill_editor
            work = Path(args.workspace)
            work.mkdir(parents=True, exist_ok=True)
            with store.lock():
                evidence = fill_editor(
                    store, project_id=args.project, task_id=args.task,
                    workspace_root=work, draft_path=args.draft,
                    approval_id=args.approval)
            return {'status': evidence['status'],
                    'editor_url': evidence['editor_url'],
                    'draft_path': evidence['draft_path'],
                    'publish_clicked': evidence['publish_clicked'],
                    'approval_id': evidence['approval_id'],
                    'approval_hash': evidence['approval_hash'],
                    'screenshots': [{'sha256': row['sha256'], 'bytes': row['bytes']}
                                    for row in evidence['screenshots']],
                    'next': ('사람이 approve <id>로 승인한 뒤 blog-editor-publish '
                             '--approval <id>를 실행하세요. 승인 전에는 게시되지 않습니다.')}, 0
        if args.command == 'blog-editor-publish':
            from .blog_editor import publish_editor
            work = Path(args.workspace)
            work.mkdir(parents=True, exist_ok=True)
            evidence = publish_editor(
                store, project_id=args.project, task_id=args.task,
                workspace_root=work, draft_path=args.draft,
                approval_id=args.approval)
            return {'status': evidence['status'],
                    'intent_id': evidence['intent_id'],
                    'editor_url': evidence['editor_url'],
                    'editor_origin': evidence['editor_origin'],
                    'site': evidence['site'], 'user': evidence['user'],
                    'post': evidence['post'], 'front': evidence['front'],
                    'publish_clicked': evidence['publish_clicked'],
                    'approval_id': evidence['approval_id'],
                    'screenshots': [{'sha256': row['sha256'], 'bytes': row['bytes']}
                                    for row in evidence['screenshots']]}, 0
        if args.command == 'blog-editor-request-fill':
            from .blog_editor import request_fill_access
            work = Path(args.workspace)
            work.mkdir(parents=True, exist_ok=True)
            request = request_fill_access(
                store, project_id=args.project, task_id=args.task,
                workspace_root=work, draft_path=args.draft)
            return {'status': 'HUMAN_APPROVAL_REQUIRED',
                    'approval_id': request['approval_id'],
                    'action_hash': request['action_hash'],
                    'editor_origin': request['editor_origin'],
                    'next': ('사람이 approve <id>로 승인한 뒤 blog-editor-fill '
                             '--approval <id>를 실행하세요.')}, 0
        if args.command == 'blog-editor-recover':
            from .blog_editor import recover_pending, verify_published_intent
            if not args.intent:
                return {'status': 'RECOVERED',
                        'intents': recover_pending(store)}, 0
            resolved = verify_published_intent(store, args.intent)
            return {'status': resolved['status'],
                    'intent_id': resolved['id'],
                    'remote_post_id': resolved['remote_post_id'],
                    'remote_link': resolved['remote_link'],
                    'remote_title': resolved['remote_title'],
                    'evidence': json.loads(resolved['evidence'] or '{}')}, 0
        if args.command == 'invest-run':
            from .investing import run_investment_workflow
            work = Path(args.workspace)
            work.mkdir(parents=True, exist_ok=True)
            rows = provenance = None
            if args.local_rows:
                try:
                    payload = json.loads(Path(args.local_rows).read_text(encoding='utf-8'))
                except (OSError, ValueError) as exc:
                    raise Blocked('로컬 시세 JSON을 읽을 수 없습니다') from exc
                rows = payload.get('rows')
                provenance = dict(payload.get('provenance') or {},
                                  provider='local-approved-fixture')
                if not provenance.get('retrieved_at'):
                    provenance['retrieved_at'] = __import__('time').time()
            with store.lock():
                result = run_investment_workflow(
                    store, project_id=args.project, task_id=args.task,
                    request=args.request, workspace_root=work,
                    rows=rows, provenance=provenance)
            report = result['report']
            return {'status': result['status'],
                    'symbol': report['request']['symbol'],
                    'provider': report['data']['provenance']['provider'],
                    'points': report['data']['points'],
                    'external_data': report['external_data'],
                    'test': {'return_pct': report['test']['total_return_pct'],
                             'benchmark_pct': report['test']['benchmark_return_pct'],
                             'mdd_pct': report['test']['mdd_pct'],
                             'trades': report['test']['trade_count']},
                    'report': result['analysis']['json_path'],
                    'markdown': result['analysis']['markdown_path'],
                    'series': result['analysis']['series_path'],
                    'series_sha256': result['analysis']['series_sha256'],
                    't5': result['verification']['id'],
                    't4': result['risk_review']['id'],
                    'orders_executed': 0}, 0
        if args.command == 'youtube-studio-run':
            from .youtube_studio import run_workflow as run_studio
            work = Path(args.workspace)
            work.mkdir(parents=True, exist_ok=True)
            with store.lock():
                result = run_studio(
                    store, project_id=args.project, task_id=args.task,
                    topic=args.topic, workspace_root=work,
                    target_seconds=args.seconds, model=args.model,
                    max_sources=args.max_sources, aspect=args.aspect)
            video = result['video']
            return {'status': result['status'],
                    'video': video['path'], 'video_sha256': video['sha256'],
                    'duration_seconds': video['duration_seconds'],
                    'aspect': video['aspect'],
                    'subtitles': video['subtitles'],
                    'thumbnail': result['thumbnail'],
                    'package': result['package']['json_path'],
                    'audio_tracks': len(result['narration']['tracks']),
                    't5': {'id': result['t5_verification']['id'],
                           'mean_volume_db': result['t5_verification']['mean_volume_db'],
                           'frames': len(result['t5_verification']['frames'])},
                    'qa': {'id': result['qa_review']['id'],
                           'citations': result['qa_review']['citations']},
                    'uploaded': False,
                    'requires_human_approval': True}, 0
        if args.command == 'youtube-content-run':
            from .youtube_content import run_content_workflow
            work = Path(args.workspace)
            work.mkdir(parents=True, exist_ok=True)
            sources = None
            if args.sources:
                try:
                    sources = json.loads(Path(args.sources).read_text(encoding='utf-8-sig'))
                except (OSError, ValueError) as exc:
                    raise Blocked('출처 JSON 파일을 읽을 수 없습니다') from exc
            assets = {}
            if args.assets:
                try:
                    assets = json.loads(Path(args.assets).read_text(encoding='utf-8-sig'))
                except (OSError, ValueError) as exc:
                    raise Blocked('시각 자료 JSON을 읽을 수 없습니다') from exc
                if not isinstance(assets, dict):
                    raise Blocked('시각 자료 JSON은 {장면 번호: 파일 경로} 형식이어야 합니다')
            with store.lock():
                result = run_content_workflow(
                    store, project_id=args.project, task_id=args.task,
                    topic=args.topic, workspace_root=work, contract=args.contract,
                    target_seconds=args.seconds, sources=sources, model=args.model,
                    reviewer_model=args.reviewer_model, assets=assets,
                    music=args.music, qa_rounds=args.qa_rounds)
            qa = result['content_qa']
            return {'status': result['status'], 'blocked': result['blocked'],
                    'title': result['plan']['title'],
                    'score': {'earned': qa['earned'], 'available': qa['available'],
                              'percent': qa['score_percent'], 'passed': qa['passed'],
                              'failed_stage': qa['failed_stage'],
                              'fix_requests': qa['fix_requests']},
                    'video': {'path': result['video']['path'],
                              'sha256': result['video']['sha256'],
                              'duration_seconds': result['video']['duration_seconds'],
                              'aspect': result['video']['aspect']},
                    'plan': result['artifacts']['content-plan.json']['path'],
                    'qa': result['artifacts']['content-qa.json']['path'],
                    'licenses': result['artifacts']['licenses.json']['path'],
                    'voice': result['voice']['status'],
                    'uploaded': False, 'requires_human_approval': True}, \
                0 if not result['blocked'] else 3
        if args.command == 'youtube-run':
            from .business import run_youtube_workflow
            try:
                sources = json.loads(Path(args.sources).read_text(encoding='utf-8-sig'))
            except (OSError, ValueError) as exc:
                raise Blocked('출처 JSON 파일을 읽을 수 없습니다') from exc
            work = Path(args.workspace)
            work.mkdir(parents=True, exist_ok=True)
            with store.lock():
                result = run_youtube_workflow(
                    store, project_id=args.project, task_id=args.task,
                    topic=args.topic, sources=sources, workspace_root=work,
                    seconds_per_scene=args.scene_seconds)
            return {'status': result['status'],
                    'requires_human_approval': result['requires_human_approval'],
                    'script': {k: result['script'][k] for k in
                               ('title', 'total_seconds', 'citations')},
                    'video': {k: result['video'][k] for k in
                              ('path', 'sha256', 'bytes', 'duration_seconds',
                               'width', 'height', 'scenes', 'has_audio')},
                    't5_verification': {k: result['t5_verification'][k] for k in
                                        ('duration_seconds', 'sha256', 'video_stream')},
                    'qa_review': {k: result['qa_review'][k] for k in
                                  ('duration_seconds', 'scenes', 'citations', 'sha256')},
                    'handoffs': [(row['from_team'], row['to_team'], row['status'])
                                 for row in result['handoffs'].values() if isinstance(row, dict)],
                    'growth': {k: result['growth'][k] for k in
                               ('status', 'team_id', 'agent_id', 'version')}}, 0
        if args.command == 'org-verify':
            from .organization import verification_chain
            with store.lock():
                return verification_chain(
                    store, project_id=args.project, task_id=args.task,
                    artifact_refs=args.ref, test_evidence=args.test_evidence,
                    qa_evidence=args.qa_evidence), 0
        if args.command == 'org-growth-propose':
            from .organization import propose_growth
            with store.lock():
                return propose_growth(
                    store, team_id=args.team, agent_id=args.agent,
                    kind=args.kind, name=args.name, content=args.content,
                    source=args.source), 0
        if args.command == 'org-growth-review':
            from .organization import review_growth
            with store.lock():
                return review_growth(
                    store, args.version_id, approved=args.approve,
                    qa_evidence=args.evidence), 0
        if args.command == 'org-growth-restore':
            from .organization import restore_growth
            with store.lock():
                return restore_growth(
                    store, args.version_id, qa_evidence=args.evidence), 0
        if args.command == 'memory-list':
            return [dict(r) for r in store.db.execute('SELECT category,name,value,source,confidence,at,expires FROM memories ORDER BY id DESC LIMIT 100')], 0
        if args.command == 'memory-set':
            if not 1 <= len(args.name) <= 80 or not 1 <= len(args.value) <= 1000:
                raise Blocked('기억 이름/내용 길이 제한')
            with store.lock():
                store.check_stop()
                store.remember(args.category, args.name, args.value, source='human CLI', confidence=1, ttl=31536000)
                store.event('', 'memory_updated', {'category': args.category, 'name': args.name})
            return {'stored': True}, 0
        if args.command == 'skill-run':
            from .skills import run
            result = run(store, Broker(args.workspace, store), args.id)
            return result, 0 if result['status'] == 'COMPLETED' else 2
        if args.command in ('codex-status', 'ask-codex'):
            from .codex_bridge import allowance, ask
            if args.command == 'codex-status': return allowance(store), 0
            return ask(store, args.question, approved=args.allow_codex), 0
        if args.command == 'stop':
            store.stop()
            return {'stopped': True}, 0
        if args.command == 'clear-stop':
            store.clear_stop()
            return {'stopped': False, 'note': '작업은 자동 재개되지 않습니다'}, 0
        if args.command == 'status':
            return store.task(args.id) if args.id else store.tasks(), 0
        if args.command == 'approvals':
            return [dict(r) for r in store.db.execute('SELECT * FROM approvals WHERE used=0')], 0
        if args.command == 'approve':
            if not sys.stdin.isatty():
                raise Blocked('승인은 사용자가 대화형 터미널에서 수행해야 합니다')
            row = store.db.execute('SELECT * FROM approvals WHERE id=? AND used=0', (args.id,)).fetchone()
            if not row:
                raise Blocked('유효한 승인 요청 없음')
            print(canonical(dict(row)), file=sys.stderr)
            if input('내용을 검토했다면 승인 ID를 그대로 입력하세요: ').strip() != args.id:
                raise Blocked('승인 취소')
            store.approve(args.id)
            return {'approved': args.id, 'expires_in_seconds': 300}, 0
        if args.command.startswith('skill-'):
            from .skills import register, rollback
            with store.lock():
                if args.command == 'skill-register':
                    path = Path(args.file)
                    if path.stat().st_size > 131072:
                        raise Blocked('스킬 파일 크기 제한')
                    result = register(store, json.loads(path.read_text(encoding='utf-8-sig')))
                else:
                    result = rollback(store, args.id)
            return result, 0
        broker = Broker(args.workspace, store)
        if args.command == 'rollback':
            with store.lock():
                broker.rollback(args.id)
            return store.task(args.id), 0
        config = {'mode': 'mock'}
        if args.config:
            path = Path(args.config).resolve()
            if path.is_relative_to(broker.root) or path.stat().st_size > 16384:
                raise Blocked('설정은 모델 작업 폴더 밖에 보관하세요')
            config = json.loads(path.read_text(encoding='utf-8-sig'))
        if args.skill is not None:
            config['skills'] = args.skill
        coordinator = Coordinator(store, broker, Router(store, config, allow_cloud=args.allow_cloud))
        if args.command in ('project-accept-plan', 'project-accept-result'):
            result = (coordinator.accept_plan if args.command == 'project-accept-plan' else coordinator.accept_result)(args.id, args.hash)
        else:
            result = coordinator.run(args.goal) if args.command == 'run' else coordinator.resume(args.id)
        return result, 0 if result['status'] == 'COMPLETED' else 2
    finally:
        store.close()


if __name__ == '__main__':
    try:
        if hasattr(sys.stdout, 'reconfigure'):
            sys.stdout.reconfigure(encoding='utf-8')
        result, code = main()
        print(canonical(result))
        raise SystemExit(code)
    except (Blocked, OSError, ValueError, TypeError, KeyError) as exc:
        print(canonical({'status': 'BLOCKED', 'reason': str(exc) if isinstance(exc, Blocked) else type(exc).__name__}))
        raise SystemExit(2)
