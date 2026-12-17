"""37-profile natural-language routing: decisions, real execution and handoffs."""
import unittest
from unittest.mock import patch

try:  # discover puts tests/ on sys.path; a single module target does not
    import test_coordinator as fixtures
except ImportError:  # pragma: no cover
    from tests import test_coordinator as fixtures
from nexus.state import Blocked


def _blog_result(topic='재택근무 생산성'):
    return {
        'dossier': {'id': 'd1', 'sources': [
            {'title': '출처 하나', 'url': 'https://example.com/1',
             'snippet': '재택근무 생산성 자료 하나입니다.', 'citation': 1},
            {'title': '출처 둘', 'url': 'https://example.com/2',
             'snippet': '재택근무 생산성 자료 둘입니다.', 'citation': 2},
        ]},
        'manuscript': {'id': 'm1', 'title': topic + ': 실무 가이드'},
        'artifact': {'path': 'blog/post-aaaaaaaaaaaa.md', 'sha256': 'a' * 64},
        'publish_draft': {'json_path': 'publish/post-aaaaaaaaaaaa.json',
                          'json_sha256': 'b' * 64,
                          'preview_path': 'publish/post-aaaaaaaaaaaa.html',
                          'preview_sha256': 'c' * 64,
                          'status': 'DRAFT_NOT_PUBLISHED'},
        'qa_review': {'id': 'q1', 'words': 520, 'source_count': 2,
                      'verified_quotes': [{'citation': 1}]},
        'status': 'DRAFT_READY_FOR_HUMAN_APPROVAL',
    }


def _youtube_result():
    return {
        'script': {'id': 's1', 'title': '대본', 'total_seconds': 45,
                   'citations': [1, 2]},
        'narration': {'id': 'n1', 'total_seconds': 44.5, 'engine': 'windows-system-speech',
                      'tracks': [{'scene': 0, 'duration_seconds': 5.0,
                                  'mean_volume_db': -21.0, 'path': 'video/audio-1/scene-00.wav',
                                  'sha256': 'e' * 64},
                                 {'scene': 1, 'duration_seconds': 12.0,
                                  'mean_volume_db': -20.0, 'path': 'video/audio-1/scene-01.wav',
                                  'sha256': 'f' * 64}]},
        'video': {'path': 'video/yt-aaaaaaaaaaaa.mp4', 'sha256': 'd' * 64,
                  'duration_seconds': 45, 'bytes': 1000, 'has_audio': True,
                  'subtitles': {'path': 'video/yt-aaaaaaaaaaaa/subtitles.srt',
                                'sha256': '1' * 64, 'bytes': 400, 'cues': 4}},
        'thumbnail': {'path': 'video/yt-aaaaaaaaaaaa/thumbnail.png',
                      'sha256': '2' * 64, 'bytes': 2000},
        'package': {'json_path': 'video/yt-aaaaaaaaaaaa/upload-package.json',
                    'json_sha256': '3' * 64,
                    'markdown_path': 'video/yt-aaaaaaaaaaaa/scenes.md',
                    'markdown_sha256': '4' * 64},
        't5_verification': {'id': 't5-1', 'duration_seconds': 45,
                            'sha256': 'd' * 64, 'video_stream': True},
        'qa_review': {'id': 'q2', 'duration_seconds': 45, 'citations': [1, 2],
                      'sha256': 'd' * 64},
        'status': 'VIDEO_READY_FOR_HUMAN_REVIEW',
    }


class WorkforceTests(unittest.TestCase):
    setUp = fixtures.CoordinatorTests.setUp

    def _events(self, task_id, kind):
        rows = self.store.db.execute(
            'SELECT data FROM events WHERE task=? AND kind=? ORDER BY seq',
            (task_id, kind)).fetchall()
        import json
        return [json.loads(row[0]) for row in rows]

    def test_a_reviewed_blog_result_is_reused_instead_of_running_again(self):
        import hashlib
        from pathlib import Path
        import nexus.workforce as workforce
        from nexus.state import digest
        root = Path(self.broker.root)
        files = {}
        for name, text in (('blog/post-aaaaaaaaaaaa.md', '원고'),
                            ('publish/post-aaaaaaaaaaaa.json', '{}'),
                            ('publish/post-aaaaaaaaaaaa.html', '<p>원고</p>')):
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8')
            files[name] = hashlib.sha256(path.read_bytes()).hexdigest()
        result = _blog_result()
        ident = self.store.create('블로그팀이 재택근무 생산성 주제로 글 써줘')
        task = self.store.task(ident)
        task.update(kind='workforce', workspace=str(root), status='RUNNING',
                    result_files=dict(files),
                    blog={'topic': '재택근무 생산성', 'review': 'q1',
                          'artifact': result['artifact']['path'],
                          'draft': result['publish_draft']['json_path']},
                    workforce={'kind': 'blog', 'status': 'RUNNING', 'steps': [dict(id=step_id, status='COMPLETED') for step_id, *_ in workforce._steps('blog', '')]})
        self.store.save(task)
        with patch('nexus.blog_live.run_blog_topic_workflow',
                   side_effect=AssertionError('재실행 금지')) as blog:
            workforce.run(self.coord,
                          '블로그팀이 재택근무 생산성 주제로 글 써줘',
                          ident=ident, kind='blog')
        blog.assert_not_called()
        saved = self.store.task(ident)
        self.assertEqual(saved['status'], 'REVIEW_REQUIRED')
        self.assertEqual(saved['result_hash'], digest(files))
        self.assertEqual(saved['workforce']['status'], 'COMPLETED')
        self.assertEqual(saved['blog']['review'], 'q1')
        self.coord._workforce_checks(saved, self.broker)

    def test_negated_status_request_never_starts_work(self):
        before = len(self.store.tasks())
        with patch('nexus.blog_live.run_blog_topic_workflow') as blog, \
                patch('nexus.youtube_studio.run_workflow') as youtube, \
                patch.object(self.model, 'planner') as planner:
            answer = self.coord.message('실행하지 말고 상태만 확인해줘')
        self.assertEqual(answer['status'], 'CHAT')
        self.assertIn('37명', answer['message'])
        self.assertEqual(len(self.store.tasks()), before)
        blog.assert_not_called()
        youtube.assert_not_called()
        planner.assert_not_called()

    def test_status_request_reports_latest_task_without_running_it(self):
        with patch('nexus.blog_live.run_blog_topic_workflow',
                   return_value=_blog_result()):
            started = self.coord.message('블로그팀이 재택근무 생산성 주제로 글 써줘')
        before = len(self.store.tasks())
        answer = self.coord.message('지금 상태 알려줘')
        self.assertEqual(answer['status'], 'CHAT')
        self.assertIn(started['task_id'][:8], answer['message'])
        self.assertEqual(len(self.store.tasks()), before)

    def test_blog_request_records_37_profile_assignment_and_activity(self):
        with patch('nexus.blog_live.run_blog_topic_workflow',
                   return_value=_blog_result()) as blog:
            answer = self.coord.message('블로그팀이 재택근무 생산성 주제로 글 써줘')
        self.assertEqual(answer['status'], 'REVIEW_REQUIRED')
        task = self.store.task(answer['task_id'])
        self.assertEqual(task['workforce']['status'], 'COMPLETED')
        plan = self._events(answer['task_id'], 'workforce_plan')[0]
        agents = {row['agent_id'] for row in plan['assignment']}
        self.assertIn('T3-2', agents)
        self.assertIn('T4-2', agents)
        self.assertIn('T5-2', agents)
        self.assertEqual(plan['head'], 'HQ-0')
        activity = self._events(answer['task_id'], 'team_activity')
        seen = {row['agent_id'].split(':', 1)[1] for row in activity}
        self.assertTrue({'HQ-0', 'T3-2', 'T3-3', 'T4-2'}.issubset(seen))
        self.assertTrue(any(row['status'] == 'completed' for row in activity))
        blog.assert_called_once()

    def test_youtube_request_collects_real_sources_and_runs_video_team(self):
        sources = [{'title': '자료1', 'url': 'https://example.com/1', 'snippet': '가' * 500},
                   {'title': '자료2', 'url': 'https://example.com/2', 'snippet': '나' * 500}]
        with patch('nexus.workforce._sources_for_topic', return_value=sources), \
                patch('nexus.youtube_studio.run_workflow',
                      return_value=_youtube_result()) as youtube:
            answer = self.coord.message('유튜브팀이 재택근무 생산성 주제로 영상 만들어줘')
        self.assertEqual(answer['status'], 'REVIEW_REQUIRED')
        youtube.assert_called_once()
        self.assertEqual(youtube.call_args.kwargs['sources'], sources)
        self.assertTrue(youtube.call_args.kwargs.get('content'),
                        '보드 유튜브 업무는 콘텐츠 파이프라인으로 실행해야 합니다')
        task = self.store.task(answer['task_id'])
        self.assertEqual(task['youtube']['video'], 'video/yt-aaaaaaaaaaaa.mp4')
        activity = self._events(answer['task_id'], 'team_activity')
        seen = {row['agent_id'].split(':', 1)[1] for row in activity}
        self.assertTrue({'T1-2', 'T1-3', 'T5-1', 'T4-2'}.issubset(seen))

    def test_collaboration_hands_blog_sources_to_youtube(self):
        sources = [{'title': f'자료{i}', 'url': f'https://example.com/{i}',
                    'snippet': '내용' * 400, 'citation': i} for i in (1, 2)]
        blog = _blog_result()
        blog['dossier']['sources'] = sources
        youtube = _youtube_result()
        with patch('nexus.blog_live.run_blog_topic_workflow', return_value=blog), \
                patch('nexus.youtube_studio.run_workflow',
                      return_value=youtube) as yt:
            answer = self.coord.message(
                '블로그와 유튜브팀이 협업해서 재택근무 생산성 주제로 작업해줘')
        self.assertEqual(answer['status'], 'REVIEW_REQUIRED')
        passed = yt.call_args.kwargs['sources']
        self.assertEqual([row['url'] for row in passed],
                         ['https://example.com/1', 'https://example.com/2'])
        task = self.store.task(answer['task_id'])
        self.assertTrue(task['youtube']['handoff'])
        handoffs = self.store.db.execute(
            'SELECT * FROM org_handoffs WHERE task_id=?', (answer['task_id'],)).fetchall()
        self.assertEqual(len(handoffs), 1)
        self.assertEqual((handoffs[0]['from_team'], handoffs[0]['to_team'],
                          handoffs[0]['status']), ('T3', 'T1', 'COMPLETED'))
        self.assertIn('blog/post-', task['next_action'])
        self.assertIn('video/yt-', task['next_action'])

    def test_code_request_uses_plan_engine_and_records_development_team(self):
        with patch.object(self.model, 'planner', return_value=fixtures.proposal()):
            answer = self.coord.message('파일을 종류별로 정리하는 프로그램을 만들어 줘')
        self.assertEqual(answer['status'], 'PLAN_REVIEW')
        task = self.store.task(answer['task_id'])
        self.assertEqual(task['kind'], 'project')
        plan = self._events(answer['task_id'], 'workforce_plan')[0]
        agents = {row['agent_id'] for row in plan['assignment']}
        self.assertTrue({'T2-1', 'T2-2', 'T5-1', 'T4-2'}.issubset(agents))
        self.assertEqual(len(task['project_plan']['steps']), 2)

    def test_failed_blog_task_resumes_same_task_with_stored_request(self):
        with patch('nexus.blog_live.run_blog_topic_workflow',
                   side_effect=[Blocked('첫 조사 실패'), _blog_result()]):
            first = self.coord.message('블로그팀이 재택근무 생산성 주제로 글 써줘')
            self.assertEqual(first['status'], 'BLOCKED')
            ident = first['task_id']
            self.assertEqual(self.store.task(ident)['workforce']['status'], 'FAILED')
            second = self.coord.message('계속해줘')
        self.assertEqual(second['task_id'], ident)
        self.assertEqual(second['status'], 'REVIEW_REQUIRED')
        task = self.store.task(ident)
        self.assertEqual(task['workforce']['attempts'], 2)
        self.assertEqual(task['workforce']['kind'], 'blog')

    def test_failed_blog_run_keeps_completed_steps_and_blames_the_real_one(self):
        # A real sprint-9 run did research and wrote a manuscript, then failed T4;
        # the saved plan showed every step PENDING and reassigned 'research'.
        def failing(*_args, **kwargs):
            task_id = kwargs['task_id']
            self.store.event(task_id, 't3_blog_live_researched',
                             {'dossier': 'd1', 'sources': 6})
            self.store.event(task_id, 't3_blog_manuscript_generated',
                             {'manuscript': 'm1', 'words': 642})
            raise Blocked('T4 사실 검수 반려: 인용 불일치')

        with patch('nexus.blog_live.run_blog_topic_workflow', side_effect=failing):
            answer = self.coord.message('블로그팀이 재택근무 생산성 주제로 글 써줘')
        self.assertEqual(answer['status'], 'BLOCKED')
        task = self.store.task(answer['task_id'])
        steps = {row['id']: row for row in task['workforce']['steps']}
        self.assertEqual(steps['research']['status'], 'COMPLETED')
        self.assertEqual(steps['write']['status'], 'COMPLETED')
        self.assertNotEqual(steps['qa']['status'], 'COMPLETED')
        self.assertIn('T4 사실 검수 반려', steps['qa']['detail'])
        # The failure is attributed to QA, not to the research that succeeded.
        self.assertNotIn('reassigned_from', steps['research'])
        self.assertEqual(steps['qa'].get('reassigned_from'), 'T4-2')

    def test_one_live_run_per_task_blocks_duplicate_execution(self):
        from nexus import workforce
        workforce._claim_run(self.store, 'task-x', note='test')
        with self.assertRaises(Blocked) as caught:
            workforce._claim_run(self.store, 'task-x')
        self.assertIn('중복', str(caught.exception))
        workforce._release_run(self.store, 'task-x', 'COMPLETED')
        workforce._claim_run(self.store, 'task-x')
        self.assertEqual(self.store.db.execute(
            'SELECT status FROM workforce_runs WHERE task=?',
            ('task-x',)).fetchone()[0], 'RUNNING')

    def test_changed_artifact_invalidates_only_that_step_and_dependents(self):
        import hashlib
        from nexus import workforce
        target = self.broker.root / 'artifact.txt'
        target.write_text('v1', encoding='utf-8')
        digest = hashlib.sha256(b'v1').hexdigest()
        task = {'id': 't1', 'workforce': {'steps': [
            {'id': 'a', 'status': 'COMPLETED', 'depends_on': [],
             'artifacts': {'artifact.txt': digest}},
            {'id': 'b', 'status': 'COMPLETED', 'depends_on': ['a'], 'artifacts': {}},
            {'id': 'c', 'status': 'COMPLETED', 'depends_on': ['b'], 'artifacts': {}},
            {'id': 'd', 'status': 'COMPLETED', 'depends_on': [], 'artifacts': {}}]}}
        self.assertEqual(workforce._revalidate_steps(self.broker.root, task), [])
        target.write_text('v2', encoding='utf-8')
        self.assertEqual(workforce._revalidate_steps(self.broker.root, task),
                         ['a', 'b', 'c'])
        statuses = {step['id']: step['status'] for step in task['workforce']['steps']}
        self.assertEqual(statuses, {'a': 'PENDING', 'b': 'PENDING', 'c': 'PENDING',
                                    'd': 'COMPLETED'})

    def test_bottleneck_report_counts_queued_steps_by_owner(self):
        from nexus import workforce
        task = self.store.create('내부 백로그 검사')
        data = self.store.task(task)
        data['workforce'] = {'status': 'RUNNING', 'steps': [
            {'id': 'a', 'owner': 'T3-3', 'status': 'PENDING', 'depends_on': []},
            {'id': 'b', 'owner': 'T3-3', 'status': 'BLOCKED', 'depends_on': []},
            {'id': 'c', 'owner': 'T3-3', 'status': 'PENDING', 'depends_on': []}]}
        self.store.save(data)
        report = workforce.bottleneck_report(self.store)
        self.assertIn(task, report['running_tasks'])
        self.assertEqual(report['queued_by_owner']['T3-3'], 3)
        self.assertIn('승인', report['recommendation'])

    def test_collaboration_topic_is_not_the_action_phrase(self):
        from nexus import workforce
        for text in ('블로그와 유튜브팀이 협업해서 재택근무 생산성 주제로 작업해줘',
                     '블로그팀과 유튜브팀이 협업해서 재택근무 생산성 주제로 작업해줘'):
            analysis = workforce.analyze_request(text)
            self.assertEqual(analysis['kind'], 'collaboration')
            self.assertEqual(analysis['topic'], '재택근무 생산성')
        youtube = workforce.analyze_request(
            '유튜브팀이 중소기업 AI 도입 주제로 영상 만들어줘')
        self.assertEqual(youtube['topic'], '중소기업 AI 도입')

    def test_collaboration_resume_starts_at_the_failed_youtube_step(self):
        import hashlib
        import json
        from nexus import workforce
        theme = '블로그와 유튜브팀이 협업해서 재택근무 생산성 주제로 작업해줘'
        ident = self.store.create(theme)
        dossier = {'id': 'd1', 'project_id': ident, 'task_id': ident,
                   'status': 'RESEARCH_VERIFIED', 'origin': 'live_web',
                   'topic': '재택근무 생산성', 'keyword': '재택근무 생산성',
                   'source_count': 2,
                   'sources': [{'citation': number, 'title': f'출처 {number}',
                                'url': f'https://example.com/{number}',
                                'snippet': '재택근무 생산성 근거 자료입니다. ' * 8,
                                'content': '재택근무 생산성 근거 자료입니다. ' * 20,
                                'archive_sha256': hashlib.sha256(
                                    ('재택근무 생산성 근거 자료입니다. ' * 20).encode()).hexdigest()}
                               for number in (1, 2)]}
        relative = 'research/youtube-dossier-d1.json'
        target = self.broker.root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(dossier, ensure_ascii=False), encoding='utf-8')
        blog = _blog_result()
        blog['dossier_archive'] = {'path': relative, 'sha256': 'e' * 64}
        with patch('nexus.blog_live.run_blog_topic_workflow', return_value=blog) as blog_run, \
                patch('nexus.youtube_studio.run_workflow',
                      side_effect=Blocked('영상 합성 실패')):
            first = workforce.run(self.coord, theme, ident=ident)
        self.assertEqual(first['status'], 'BLOCKED')
        blog_run.assert_called_once()
        self.assertEqual(self.store.task(ident)['workforce']['status'], 'FAILED')
        with patch('nexus.blog_live.run_blog_topic_workflow') as blog_again, \
                patch('nexus.youtube_studio.run_workflow',
                      return_value=_youtube_result()) as youtube:
            resumed = workforce.resume(self.coord, self.store.task(ident))
        blog_again.assert_not_called()
        youtube.assert_called_once()
        self.assertEqual(resumed['status'], 'REVIEW_REQUIRED')
        self.assertEqual(resumed['workforce']['attempts'], 2)
        self.assertEqual(resumed['youtube']['video'], 'video/yt-aaaaaaaaaaaa.mp4')
        self.assertEqual(resumed['workforce']['status'], 'COMPLETED')

    def test_assignment_picks_capable_members_and_avoids_duplicate_load(self):
        from nexus import workforce
        by_step = {row['step']: row['agent_id']
                   for row in workforce._assignment('blog', self.store)}
        self.assertEqual(by_step['research'], 'T3-2')
        self.assertEqual(by_step['write'], 'T3-3')
        self.assertEqual(by_step['qa'], 'T4-2')
        self.assertEqual(by_step['browser'], 'T5-2')
        self.assertNotEqual(by_step['research'], by_step['write'])
        task = self.store.create('부하 테스트')
        data = self.store.task(task)
        data['status'] = 'RUNNING'
        data['workforce'] = {'status': 'RUNNING', 'steps': [
            {'id': 'x', 'owner': 'T3-2', 'status': 'PENDING'},
            {'id': 'y', 'owner': 'T3-2', 'status': 'RUNNING'}]}
        self.store.save(data)
        loaded = {row['step']: row['agent_id']
                  for row in workforce._assignment('blog', self.store)}
        self.assertNotEqual(loaded['research'], 'T3-2')
        excluded = {row['step']: row['agent_id']
                    for row in workforce._assignment('blog', self.store,
                                                     exclude={'T3-3'})}
        self.assertNotEqual(excluded['write'], 'T3-3')

    def test_team_memory_is_not_visible_to_another_team(self):
        from nexus import workforce
        from nexus.organization import share_memory
        share_memory(self.store, scope='team:T3', name='tone',
                     value={'style': 'fact-first'}, source='test')
        seen = workforce.memory_visible(self.store, agent_id='T3-3',
                                        scope='team:T3', name='tone')
        self.assertEqual(seen['value'], {'style': 'fact-first'})
        with self.assertRaises(Blocked):
            workforce.memory_visible(self.store, agent_id='T2-2',
                                     scope='team:T3', name='tone')

    def test_approved_backlog_is_selected_only_when_idle(self):
        from nexus import workforce
        ident = self.store.request_approval('', {'kind': 'backlog', 'goal': '내부 점검'})
        self.store.approve(ident, ttl=300)
        queued = workforce.enqueue_backlog(self.store, '승인된 내부 점검 실행',
                                           approval_id=ident)
        picked = workforce.next_backlog(self.store)
        self.assertEqual(picked['task'], queued['task'])
        plan = workforce.resource_plan(self.store)
        self.assertEqual(plan['max_concurrent_local_models'], 1)
        self.assertIsNone(plan['vram_used_mb'])

    def test_failed_step_is_reassigned_to_a_different_capable_member(self):
        with patch('nexus.blog_live.run_blog_topic_workflow',
                   side_effect=Blocked('실제 조사 실패')):
            answer = self.coord.message('블로그팀이 재택근무 생산성 주제로 글 써줘')
        self.assertEqual(answer['status'], 'BLOCKED')
        events = self._events(answer['task_id'], 'workforce_reassigned')
        self.assertEqual(len(events), 1)
        self.assertNotEqual(events[0]['from'], events[0]['to'])
        task = self.store.task(answer['task_id'])
        step = next(row for row in task['workforce']['steps']
                    if row['id'] == events[0]['step'])
        self.assertEqual(step['owner'], events[0]['to'])
        self.assertEqual(task['workforce']['reassignments'], 1)

    def test_two_projects_keep_separate_topics_and_drafts(self):
        first = _blog_result('재택근무 생산성')
        second = _blog_result('AI 거버넌스')
        with patch('nexus.blog_live.run_blog_topic_workflow',
                   side_effect=[first, second]):
            one = self.coord.message('블로그팀이 재택근무 생산성 주제로 글 써줘')
            two = self.coord.message('블로그팀이 AI 거버넌스 주제로 글 써줘')
        self.assertNotEqual(one['task_id'], two['task_id'])
        self.assertEqual(self.store.task(one['task_id'])['blog']['topic'], '재택근무 생산성')
        self.assertEqual(self.store.task(two['task_id'])['blog']['topic'], 'AI 거버넌스')


if __name__ == '__main__':
    unittest.main()
