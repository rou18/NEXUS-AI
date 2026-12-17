from unittest.mock import Mock,patch
import pytest
from nexus import local
from nexus.compute import ComputeManager
from nexus.state import Blocked,Store
import test_compute as compute_cases
import test_coordinator as projects


@pytest.mark.parametrize("status,body",[(500,b"{}"),(200,b"not-json")])
def test_invalid_model_response_cannot_mark_node_healthy(status,body):
    manager=Mock(config={})
    conn=Mock(sock=None)
    conn.getresponse.return_value=Mock(status=status,read=Mock(return_value=body))
    with patch.object(local,'_target',return_value=(manager,'worker','127.0.0.1',1)), \
            patch.object(local.http.client,'HTTPConnection',return_value=conn):
        with pytest.raises(Blocked):
            local.request('/api/show',{'model':'qwen3:8b'},Mock())
    manager.note_success.assert_not_called()
    manager.note_failure.assert_called_once()


def test_gpu_lease_is_per_resident_model():
    m=ComputeManager(compute_cases.manager_config(12340,12341))
    m._nodes['worker'].update(online=True,gpu_state='active',loaded=[
        {'name':'qwen3:8b','size_vram':999},{'name':'qwen2.5-coder:14b','size_vram':0}])
    with pytest.raises(Blocked):
        m.lease('worker','qwen2.5-coder:14b',timeout=0)


@pytest.mark.parametrize('fault',['missing','duplicate','foreign','status','hash'])
def test_parent_cannot_accept_broken_children(fault):
    c=projects.CoordinatorTests()
    try:
        c.setUp()
        parent=c.coord.run('프로젝트: two files')
        c.coord.accept_plan(parent['id'],parent['plan_hash'])
        t=c.coord.resume(parent['id'])
        assert t['status']=='REVIEW_REQUIRED'
        if fault=='missing':
            t['children'].pop()
        elif fault=='duplicate':
            t['children'][1]=t['children'][0]
        else:
            child=c.store.task(t['children'][0])
            child[{'foreign':'parent_id','status':'status','hash':'contract_hash'}[fault]]='FAILED'
            c.store.save(child)
        c.store.save(t)
        with pytest.raises(Blocked):
            c.coord.accept_result(t['id'],t['result_hash'])
    finally:
        c.doCleanups()

def test_backup_and_report_path_with_fragment(tmp_path):
    from nexus import schema,backup,office_ops
    from nexus.task_board import Board
    path=tmp_path/'work #1'/'board.db'
    b=Board(path)
    try:
        i=b.register(dict(title='작업',detail='',team='dev',status='대기',priority='보통'))[0]['id']
        backup._copy_sqlite(path,path.with_name('copy.db'))
        assert schema.integrity(path)[0]=='ok'
        assert office_ops._board_rows(path,[i])
    finally:b.close()
