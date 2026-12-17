from contextlib import closing

import pytest

from nexus import office_data, task_board
from nexus.state import Store


@pytest.mark.parametrize('status,board_state,expected,stage', [
    ('REVIEW_REQUIRED','cancelled','CANCELLED','차단'),
    ('RUNNING','cancelled','CANCELLED','차단'),
    ('COMPLETED','done','COMPLETED','완료'),
    ('REVIEW_REQUIRED','blocked','REVIEW_REQUIRED','검수'),
])
def test_priority_and_cleanup(tmp_path,status,board_state,expected,stage):
    with closing(Store(tmp_path)) as store:
        ident=store.create('board',board_context={'board_task':4})
        task=store.task(ident)
        task.update(status=status,workforce={'status':'RUNNING','steps':[
            {'id':'work','status':'PENDING','owner':'T3-3'}]})
        store.save(task)
        store.event(ident,'team_activity',dict(role='T3-3',status='working',step='work'))
        mapping={4:dict(nexus_id=ident,state=board_state)}
        view=task_board.office_view(tmp_path, executions=mapping)['live']
        assert view['tasks'][0]['status']==expected
        assert view['tasks'][0]['stage']==stage
        assert view['summary']['running_tasks']==0
        row=next(r for r in view['agents'] if r['id']=='T3-3')
        assert row['state']=='idle' and row['current'] is None
        assert store.task(ident)['status']==status


def test_idle_staff_have_no_blocked_current(tmp_path):
    with closing(Store(tmp_path)) as store:
        ident=store.create('blocked')
        task=store.task(ident)
        task.update(status='BLOCKED',workforce={'status':'FAILED','steps':[
            {'id':'work','status':'PENDING','owner':'T3-3'}]})
        store.save(task)
        view=office_data.snapshot(store)
        row=next(r for r in view['agents'] if r['id']=='T3-3')
        assert row['state']=='idle' and row['current'] is None
        assert view['summary']['blocked_steps']==1
