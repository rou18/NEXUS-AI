from nexus import office_data
from nexus.state import Store


def test_recent_result_and_terminal_task(tmp_path):
    s=Store(tmp_path/'state')
    try:
        for status, value in [('COMPLETED','a'), ('CANCELLED','b')]:
            t=s.task(s.create('작업'))
            t.update(status=status, agent_id='T2-2',result_files={'summary.txt':value*64},
                     workforce={'steps':[dict(id='build',owner='T2-2',status='PENDING')]})
            s.save(t)
        s.event(t['id'],'local_start',{'node':'desktop-gpu','model':'m','role':'writer'})
        s.event(t['id'],'local_result',{'model':'m','role':'writer','done_reason':'stop'})
        s.event(t['id'],'local_start',{'node':'master','model':'next','role':'writer'})
        snapshot=office_data.snapshot(s)
        agent=next(r for r in snapshot['agents'] if r['id']=='T2-2')
        assert not agent['current']
        assert not any(r['owner']=='T2-2' for r in snapshot['queue'])
        assert agent['recent_work'][0]['model_actual']=='m'
        assert agent['recent_work'][0]['node']=='desktop-gpu'
        assert snapshot['deliverables']['summary.txt']=='b'*64
    finally:s.close()
