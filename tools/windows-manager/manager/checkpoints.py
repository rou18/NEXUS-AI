"""Inspect the NEXUS store without importing its mutating constructors."""
import argparse
import hashlib
import json
import os
import re
import sqlite3
import tempfile
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path


LIMIT = 16
GROUPS = ('resumable', 'needs_approval', 'needs_input', 'failed_unverified', 'parent_only', 'terminal')
TERMINAL = {'COMPLETED', 'ROLLED_BACK'}
KNOWN = TERMINAL | {'FAILED', 'BLOCKED', 'PLAN_REVIEW', 'REVIEW_REQUIRED', 'NEEDS_INPUT',
                    'READY', 'APPROVED', 'RUNNING', 'TESTING', 'PLANNED'}


def digest(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()
    return hashlib.sha256(encoded).hexdigest()


def public_id(ident):
    if isinstance(ident, str) and re.fullmatch('[0-9a-f]{32}', ident):
        return ident
    return 'hashed-' + digest(ident)[:20]


def state_directory(root):
    profile = root / 'config' / 'install.local.json'
    if not profile.exists():
        return root / '.nexus'
    if profile.stat().st_size > 4096:
        raise ValueError('profile')
    paths = json.loads(profile.read_text(encoding='utf-8-sig'))
    if set(paths) != {'state', 'workspace'} or not all(
            isinstance(v, str) and Path(v).is_absolute() for v in paths.values()):
        raise ValueError('profile')
    return Path(paths['state'])


def classify(db, task, status, approvals):
    if status in TERMINAL:
        return 'terminal'
    if status in {'PLAN_REVIEW', 'REVIEW_REQUIRED'} or (approvals[task['id']] and status == 'BLOCKED'):
        return 'needs_approval'
    if status == 'NEEDS_INPUT':
        return 'needs_input'
    if status not in {'READY', 'APPROVED', 'RUNNING', 'TESTING'}:
        return 'failed_unverified'
    project = task.get('kind') == 'project'
    plan = task.get('project_plan' if project else 'plan')
    cursor = task.get('step_cursor' if project else 'cursor')
    items = plan.get('steps' if project else 'actions') if isinstance(plan, dict) else None
    if not isinstance(items, list) or not items or type(cursor) is not int or not 0 <= cursor <= len(items):
        return 'failed_unverified'
    hashed = digest(plan)
    if task.get('accepted_plan' if project else 'approved_plan') != hashed:
        return 'failed_unverified'
    if project and task.get('plan_hash') != hashed:
        return 'failed_unverified'
    if project:
        children = task.get('children')
        if not isinstance(children, list) or len(children) not in (cursor, cursor + 1) or len(children) > len(items):
            return 'failed_unverified'
        for index, child in enumerate(children):
            row = db.execute('SELECT data FROM tasks WHERE id=?', (child,)).fetchone()
            if not row:
                return 'failed_unverified'
            child_task = json.loads(row[0])
            if (child_task.get('parent_id') != task['id'] or child_task.get('id') != child or
                    child_task.get('kind') == 'project' or
                    (index < cursor and child_task.get('status') != 'COMPLETED')):
                return 'failed_unverified'
            if index == cursor and child_task.get('status') != 'COMPLETED':
                child_group = classify(db, child_task, child_task.get('status'), approvals)
                if child_group != 'parent_only':
                    return 'needs_approval' if child_group == 'needs_approval' else 'failed_unverified'
    if approvals[task['id']]:
        return 'needs_approval'
    return 'parent_only' if task.get('parent_id') else 'resumable'


def inventory(state):
    stop = state / 'STOP'
    stopped = stop.exists()
    counts = dict.fromkeys(GROUPS, 0)
    tasks = {key: [] for key in GROUPS if key != 'terminal'}
    statuses = Counter()
    pending = hashlib.sha256()
    # A single deferred read transaction covers tasks, approvals, queues and file backups.
    with closing(sqlite3.connect((state / 'state.db').resolve().as_uri() + '?mode=ro',
                                 uri=True, timeout=3)) as db:
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        approvals = Counter()
        for ident, task, hashed, action, expires in db.execute(
                'SELECT id,task,hash,action,expires FROM approvals WHERE used=0 ORDER BY id'):
            approvals[task] += 1
            pending.update(digest(['approval', ident, task, hashed, action, expires]).encode())
        file_counts = Counter()
        file_digests = defaultdict(hashlib.sha256)
        for task, path, before, after in db.execute('SELECT task,path,before,after FROM checkpoints ORDER BY task,path'):
            file_counts[task] += 1
            before_hash = hashlib.sha256(before).hexdigest() if before is not None else None
            file_digests[task].update(digest([path, before_hash, after]).encode())
        adaptive = set()
        issues = []
        adaptive_count = 0
        if 'adaptive_jobs' in tables:
            for ident, raw in db.execute("SELECT id,report FROM adaptive_jobs WHERE status='open' ORDER BY id"):
                adaptive_count += 1
                pending.update(digest(['adaptive', ident, raw]).encode())
                project = json.loads(raw).get('project_id')
                if project:
                    adaptive.add(project)
                if len(issues) < LIMIT:
                    issue_id = ident if re.fullmatch('[0-9a-f]{16}', ident) else public_id(ident)
                    issues.append({'id': issue_id, 'status': 'open', 'project_id': public_id(project) if project else None})
        api = Counter()
        if 'api_jobs' in tables:
            for number, task, status, operation in db.execute(
                    "SELECT id,task,status,operation FROM api_jobs WHERE status IN ('queued','running') ORDER BY id"):
                api[status] += 1
                pending.update(digest(['api', number, task, status, operation]).encode())
        hold_agents = False
        for ident, raw in db.execute('SELECT id,data FROM tasks ORDER BY id'):
            task = json.loads(raw)
            if task['id'] != ident:
                raise ValueError('task identity')
            status = task['status'] if task['status'] in KNOWN else 'UNKNOWN'
            group = classify(db, task, status, approvals)
            statuses[status] += 1
            counts[group] += 1
            if status in {'READY', 'RUNNING'} and ident in adaptive:
                hold_agents = True
            if task.get('improvement_job') and status == 'PLANNED':
                hold_agents = True  # Interrupted between adaptive project insertion and planner handoff.
            if group == 'terminal':
                continue
            backup = file_digests[ident].hexdigest() if ident in file_digests else None
            pending.update(digest(['task', ident, raw, backup]).encode())
            if len(tasks[group]) < LIMIT:
                stage = task.get('next_action')
                entry = {'id': public_id(ident), 'status': status, 'checkpoint_files': file_counts[ident],
                         'stage': stage if stage in ('planner', 'worker', 'critic', 'broker', 'validator') else status}
                for key in ('cursor', 'step_cursor'):
                    if type(task.get(key)) is int and 0 <= task[key] < 2**63:
                        entry[key] = task[key]
                for key in ('plan_hash', 'contract_hash', 'approved_plan', 'accepted_plan', 'result_hash'):
                    if isinstance(task.get(key), str) and re.fullmatch('[a-f0-9]{64}', task[key]):
                        entry[key] = task[key]
                if task.get('parent_id'):
                    entry['parent_id'] = public_id(task['parent_id'])
                tasks[group].append(entry)
    stopped = stopped or stop.exists()
    pending_count = sum(counts.values()) - counts['terminal'] + sum(approvals.values()) + sum(api.values()) + adaptive_count
    return {'ok': True, 'emergency_stop': stopped, 'hold_agents': stopped or hold_agents,
            'hold_api': stopped or bool(api), 'counts': counts, 'statuses': dict(statuses), 'tasks': tasks,
            'total_tasks': sum(counts.values()), 'open_adaptive_issues': adaptive_count, 'open_issues': issues,
            'active_api_jobs': dict(api),
            'unused_approvals': sum(approvals.values()), 'pending_count': pending_count,
            'checkpoint_sha256': pending.hexdigest(), 'sample_limit_per_group': LIMIT}


def valid_snapshot(value):
    return (isinstance(value, dict) and set(value) == {'boot_id', 'pending_count', 'sha256'}
            and isinstance(value['boot_id'], str) and re.fullmatch(r'[a-zA-Z0-9.+:_-]{1,100}', value['boot_id'])
            and type(value['pending_count']) is int and value['pending_count'] >= 0
            and isinstance(value['sha256'], str) and re.fullmatch('[0-9a-f]{64}', value['sha256']))


class ReviewRejected(ValueError):
    pass


def boot_snapshot(record):
    return {key: record[key] for key in ('boot_id', 'pending_count', 'sha256')}


def comparison_state(pair):
    if (not isinstance(pair, dict) or set(pair) != {'before', 'after'} or
            not all(valid_snapshot(item) for item in pair.values())):
        raise ValueError('journal evidence')
    before, after = pair['before'], pair['after']
    if before['boot_id'] == after['boot_id']:
        raise ValueError('journal boot comparison')
    if before['pending_count'] != after['pending_count'] or before['sha256'] != after['sha256']:
        return 'new_boot_checkpoints_changed'
    return 'new_boot_checkpoints_matched' if after['pending_count'] else 'new_boot_no_pending'


def record_boot(path, boot_id, report, source, ack):
    if path.name != 'boot.json' or not re.fullmatch(r'[a-zA-Z0-9.+:_-]{1,100}', boot_id):
        raise ValueError('journal or boot id')
    current = {'version': 2, 'boot_id': boot_id, 'source': source, 'pending_count': report['pending_count'],
               'sha256': report['checkpoint_sha256'], 'last_transition': None, 'last_mismatch': None,
               'acknowledgement': None, 'last_comparison': None}
    state = 'baseline'
    if path.exists():
        if path.stat().st_size > 4096:
            raise ValueError('journal')
        old = json.loads(path.read_text(encoding='utf-8'))
        if isinstance(old, dict) and old.get('last_transition') is None:
            old.setdefault('last_comparison', None)
        if (set(old) != set(current) or old['version'] != 2 or old['source'] != source
                or not valid_snapshot(boot_snapshot(old))):
            raise ValueError('journal')
        previous = old['last_transition']
        comparison = old['last_comparison']
        if previous != (comparison_state(comparison) if comparison is not None else None):
            raise ValueError('journal transition')
        mismatch = old['last_mismatch']
        if mismatch is not None and comparison_state(mismatch) != 'new_boot_checkpoints_changed':
            raise ValueError('journal mismatch')
        acknowledgement = old['acknowledgement']
        if acknowledgement is not None and (mismatch is None or not valid_snapshot(acknowledgement)):
            raise ValueError('journal acknowledgement')
        if previous == 'new_boot_checkpoints_changed' and mismatch is None:
            raise ValueError('missing mismatch evidence')
        current.update(last_mismatch=mismatch, acknowledgement=acknowledgement)
        if old['boot_id'] == boot_id:
            state = 'same_boot'
            current['last_transition'] = previous
            current['last_comparison'] = comparison
        else:
            comparison = {'before': boot_snapshot(old), 'after': boot_snapshot(current)}
            state = comparison_state(comparison)
            if state == 'new_boot_checkpoints_changed':
                current.update(last_mismatch=comparison, acknowledgement=None)
            current['last_comparison'] = comparison
            current['last_transition'] = state
    review = current['last_mismatch'] is not None and current['acknowledgement'] is None
    if ack is not None:
        if state != 'same_boot' or not review or not re.fullmatch('[a-f0-9]{64}', ack) or ack != current['sha256']:
            raise ReviewRejected('Current boot, outstanding review, and current checkpoint digest required')
        current['acknowledgement'] = boot_snapshot(current)
        state = 'acknowledged'
        review = False
    if review:
        report['hold_agents'] = report['hold_api'] = True
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as handle:
            temp = Path(handle.name)
            json.dump(current, handle, separators=(',', ':'))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
    return {'state': state, 'last_transition': current['last_transition'],
            'last_comparison': current['last_comparison'],
            'last_mismatch': current['last_mismatch'], 'acknowledgement': current['acknowledgement'],
            'review_required': review,
            'checkpoint_persistence_verified': not review and state == 'new_boot_checkpoints_matched'}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--boot-id')
    parser.add_argument('--journal', type=Path)
    parser.add_argument('--ack-digest')
    args = parser.parse_args()
    emergency_stop = None
    try:
        state = state_directory(args.root.resolve())
        emergency_stop = (state / 'STOP').exists()
        report = inventory(state)
        emergency_stop = report['emergency_stop']
        if args.journal is not None or args.boot_id is not None or args.ack_digest is not None:
            if not args.boot_id or args.journal is None:
                raise ValueError('boot options')
            source = digest(os.path.normcase(str(state.resolve())))
            report['boot'] = record_boot(args.journal, args.boot_id, report, source, args.ack_digest)
    except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError, KeyError, RecursionError) as exc:
        report = {'ok': False, 'error': type(exc).__name__, 'emergency_stop': emergency_stop,
                  'hold_agents': True, 'hold_api': True}
    print(json.dumps(report, separators=(',', ':')))
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
