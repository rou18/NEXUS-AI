"""Reproducers for real board, workforce and restart boundaries."""
import time
from unittest.mock import patch

import pytest
from nexus.ai_dev import _clean_file

from nexus import staffing
from nexus.board_engine import Bridge
from nexus.state import Store, Blocked
from nexus.task_board import Board, Conflict


def test_read_only_state_with_fragment_in_path(tmp_path):
    from nexus.board_engine import read_task
    root = tmp_path / 'work #1'
    store = Store(root)
    ident = store.create('work')
    store.close()
    assert read_task(root, ident)['id']==ident
    assert not (tmp_path / 'work ').exists()


def test_truncated_source_rejected_before_overwriting_good_files():
    with pytest.raises(Blocked,match='analyzer.py:2'):
        _clean_file({}, 'analyzer.py', "import csv\nprint(f'{ext},{data[", {'analyzer.py':'import csv\n'})


@pytest.fixture
def b(tmp_path):
    board = Board(tmp_path / 'b.db')
    try:
        yield board
    finally:
        board.close()


def add(b, **extra):
    return b.register(dict(title='test', detail='', team='dev', status='대기',
                           priority='보통', **extra))[0]['id']


def review(b):
    i = add(b)
    b.finish(i, 'blocked', engine_status='REVIEW_REQUIRED', board_status='검토중',
             lease_id=b.claim_leases()[i], progress={'result_hash': 'h'})
    return i


def test_accept_waits_for_engine_before_dependency(b):
    i = review(b)
    j = add(b, depends_on=[i])
    b.patch(i, {'status': '완료'})
    b.request_accept(i)
    assert j not in b.claim_leases()


def test_rework_cannot_replace_queued_accept(b):
    i = review(b)
    b.request_accept(i)
    with pytest.raises(Conflict):
        b.request_rework(i, 'reject')


def test_accept_cannot_replace_rework(b):
    i = review(b)
    b.request_rework(i, 'fix')
    assert not b.request_accept(i)
    assert b.execution(i)['outbox']['operation'] == 'rework'


def test_expired_cannot_finish_without_sweeper(b):
    i = add(b)
    now = time.time()+1
    token = b.claim_leases(now=now, lease_seconds=10)[i]
    with patch('nexus.task_board.time.time', return_value=now+11):
        assert b.finish(i, 'done', lease_id=token) is None


def test_no_renew_after_expiration(b):
    i = add(b)
    now = time.time()+1
    token = b.claim_leases(now=now, lease_seconds=10)[i]
    assert not b.renew(i, now=now+11, lease_id=token)


def test_old_lease_cannot_hold_new_job(b, tmp_path):
    i = add(b, inputs=['missing.txt'])
    first = b.claim_leases()[i]
    now = time.time()+1000
    b.expire_leases(now=now)
    second = b.claim_leases(now=now+1)[i]
    Bridge(b, tmp_path/'state', tmp_path/'work', {}).deliver(i, first)
    assert b.execution(i)['outbox']['lease_id'] == second


def test_mixed_failures_block_completion():
    task = {'result_files':{'x':'a'}, 'evidence':{'project_checks':[{'passed':True},{'passed':False}]}}
    assert not Bridge.completion_evidence(task, {'files':['x']})[0]


def test_creation_crash_does_not_leave_unbound_task(tmp_path,b):
    i = add(b)
    bridge = Bridge(b, tmp_path/'state', tmp_path/'work', {})
    original = Store.save
    def crash(store, task):
        if task.get('board_task'):
            raise RuntimeError('power loss')
        return original(store, task)
    with patch.object(Store, 'save', crash), pytest.raises(RuntimeError):
        bridge._create(b.get(i))
    store = Store(tmp_path/'state')
    try:
        assert not list(store.tasks())
    finally:
        store.close()


@pytest.fixture
def s(tmp_path):
    store = Store(tmp_path/'s')
    task = store.task(store.create('handover'))
    task.update(status='RUNNING', workforce={'steps':[
        {'owner':'T2-1','id':'build','status':'FAILED','detail':'bad output'}]})
    store.save(task)
    try:
        yield store, task
    finally:
        store.close()


def test_reassignment_really_changes_owner(s):
    store, task = s
    row = staffing.handover_failed(store, task_id=task['id'], reason='repair')
    step = store.task(task['id'])['workforce']['steps'][0]
    assert step['owner'] == row['to'] and step['status'] == 'PENDING'


@pytest.mark.parametrize('target',['T2-1','T2-L'])
def test_handover_rejects_self_or_lead(s,target):
    store, task = s
    with pytest.raises(Blocked):
        staffing.handover_failed(store, task_id=task['id'], to_agent=target, reason='repair')


def test_invalid_difficulty(s):
    with pytest.raises(Blocked):
        staffing.plan(s[0],team_id='T2',need='code',difficulty='unknown')


def test_completed_work_not_reassigned(s):
    store, task = s
    task.update(status='COMPLETED', created_at=1)
    task['workforce']['steps'][0]['status']='PENDING'
    store.save(task)
    assert not staffing.reassign_long_waiting(store)['moved']


def test_unowned_step_is_not_lead_pass(s):
    store, task = s
    steps=task['workforce']['steps']
    steps[0]['status']='COMPLETED'
    steps.append({'id':'qa', 'status':'PENDING'})
    store.save(task)
    assert staffing.lead_review(store,task_id=task['id'])['verdict']=='FAIL'

@pytest.mark.parametrize("interrupt", [True, False])
def test_revision_recovered_across_freeze_or_resource_wait(tmp_path,b,interrupt):
    i = add(b)
    bridge=Bridge(b,tmp_path/'state',tmp_path/'work',{})
    task=b.get(i)
    old=bridge._create(task)
    state=Store(tmp_path/'state')
    try:
        t=state.task(old)
        t['status']='REVIEW_REQUIRED'
        t['result_hash']='h'
        state.save(t)
        lease=b.claim_leases()[i]
        b.link(i,old,lease_id=lease)
        b.finish(i,'blocked',engine_status='REVIEW_REQUIRED',board_status='검토중',
                 lease_id=lease,progress={'result_hash':'h'})
        b.request_rework(i,'repair actual defect')
        lease=b.claim_leases()[i]
        if interrupt:
            with patch.object(b,'link',side_effect=RuntimeError('process crash')),pytest.raises(RuntimeError):
                bridge._rework(task,old,b.execution(i),lease)
        else:
            bridge._rework(task,old,b.execution(i),lease)
        expected=state.task(old)['superseded_by']
        b.wait(i,'GPU offline',0,lease_id=lease)
        again=b.claim_leases()[i]
        e=b.execution(i)
        assert bridge._rework(task,e['nexus_id'],e,again)==expected
        assert len(state.tasks())==2
        assert 'repair actual defect' in state.task(expected)['goal']
    finally:state.close()

def test_dispatch_cannot_invent_capabilities():
    from nexus import workforce as w, organization as org
    assert w.select_agent(None,'T3','code') is None
    for kind in ['investment','shorts','blog','production','youtube','local_app','report','review']:
        for step in w._assignment(kind):
            assert step['tool'] in org.profile(step['agent_id'])['allowed_tools']


def test_no_fallback_to_excluded_or_full_members():
    from nexus import workforce as w
    members=[f'T3-{i}' for i in range(1,6)]
    assert w.select_agent(None,'T3','write',load=dict.fromkeys(members,2)) is None
    with pytest.raises(Blocked):
        w._assignment('blog',exclude=members)
