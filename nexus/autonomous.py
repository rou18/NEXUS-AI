"""NEXUS 2.0 P1-4: 24-hour autonomous operation scheduler, rate-limit / quota health manager."""
import time
from .state import Blocked
from .organization import ensure_schema


def autonomous_status(store):
    """Return operational health summary for 24h autonomous operation, rate limits, and queues."""
    ensure_schema(store)
    store.check_stop()
    now = time.time()
    
    cooldowns = []
    try:
        rows = store.db.execute("SELECT name, value, expires FROM memories WHERE category='provider'").fetchall()
        for row in rows:
            if row['expires'] and row['expires'] > now:
                cooldowns.append({'provider': row['name'], 'expires_in': row['expires'] - now})
    except Exception:
        pass
        
    calls_summary = {'total_calls': 0, 'reserved_cost': 0.0}
    try:
        row = store.db.execute('SELECT count(*), coalesce(sum(reserved),0) FROM calls').fetchone()
        if row:
            calls_summary = {'total_calls': row[0], 'reserved_cost': row[1]}
    except Exception:
        pass
        
    queued_tasks = 0
    try:
        row = store.db.execute("SELECT count(*) FROM api_jobs WHERE status='queued'").fetchone()
        if row:
            queued_tasks = row[0]
    except Exception:
        pass

    try:
        store.check_stop()
        status_str = 'HEALTHY'
    except Blocked:
        status_str = 'STOPPED'

    return {
        'schema': 1,
        'status': status_str,
        'free_model_policy': 'strict_zero_cost_fail_closed',
        'cooldowns': cooldowns,
        'calls_summary': calls_summary,
        'queued_backlog': queued_tasks,
        'checked_at': now,
    }


def run_autonomous_scheduler_tick(store, service=None):
    """Process one tick of 24h autonomous background backlog or health check."""
    ensure_schema(store)
    store.check_stop()
    status = autonomous_status(store)
    if status['cooldowns']:
        return {'status': 'COOLDOWN', 'detail': status['cooldowns']}
    return {'status': 'IDLE_OR_READY', 'backlog': status['queued_backlog']}
