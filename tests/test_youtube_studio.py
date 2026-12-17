"""T1 유튜브 스튜디오: 로컬 LLM 대본 → SAPI 음성 → FFmpeg MP4 → T5/T4 검증.

기본 스위트는 형식·검증 게이트를 고정 응답으로 확인하고, 실제 음성/영상 파일을
만드는 통합 검사는 `NEXUS_MEDIA_TESTS=1`일 때 실행한다.
"""
import hashlib
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from nexus import youtube_studio
from nexus.state import Blocked, InfrastructureError, Store

SOURCES = [
    {'citation': 1, 'title': '재택근무 생산성 연구',
     'url': 'https://example1.com/report', 'engine': 'test',
     'snippet': '연구 결과 생산성이 12% 증가했습니다.',
     'content': ('재택근무 생산성 연구에 따르면 원격 근무자는 사무실 근무자보다 집중 시간이 '
                 '늘어났습니다. 2025년 조사에서 생산성이 12% 증가했습니다. 다만 직무에 따라 '
                 '차이가 컸습니다.') * 3,
     'content_chars': 600, 'content_sha256': 'a' * 64, 'fetched_at': 1.0},
    {'citation': 2, 'title': '원격 협업 도구 조사',
     'url': 'https://example2.com/study', 'engine': 'test',
     'snippet': '협업 도구 도입률은 48%였습니다.',
     'content': ('원격 협업 도구 조사에서는 협업 도구 도입률이 48%로 나타났습니다. '
                 '회의 시간은 줄고 문서 기반 협업이 늘었습니다. 보안 정책이 도입의 걸림돌이었습니다.') * 3,
     'content_chars': 600, 'content_sha256': 'b' * 64, 'fetched_at': 1.0},
]

SCRIPT_RESULT = {
    'title': '재택근무 생산성, 실제 자료로 확인한 핵심',
    'hook': ('재택근무 생산성은 정말 올라갈까요? 실제 조사 자료를 보면 '
             '집중 시간과 협업 방식이 함께 달라집니다.'),
    'scenes': [
        {'heading': '집중 시간의 변화',
         'narration': '재택근무 생산성 연구에 따르면 원격 근무자는 집중 시간이 늘었고, '
                      '2025년 조사에서 생산성은 12% 증가했습니다. '
                      '다만 직무에 따라 차이가 컸습니다.',
         'citation': 1},
        {'heading': '협업 도구와 회의',
         'narration': '원격 협업 도구 조사에서는 도입률이 48%였습니다. 회의 시간은 줄고 '
                      '문서 기반 협업이 늘었지만 보안 정책이 걸림돌이었습니다. '
                      '운영 규칙이 더 중요하다는 지적도 있었습니다.',
         'citation': 2},
        {'heading': '직무별 차이',
         'narration': '재택근무 생산성 연구는 직무별 차이가 크다고 밝혔습니다. '
                      '집중 시간이 늘어난 직무도 있고 협업이 중요한 직무는 달랐습니다. '
                      '따라서 우리 조직의 직무 구조를 먼저 확인해야 합니다.',
         'citation': 1},
    ],
    'outro': ('수치는 조사 조건과 직무에 따라 다르니 원문의 범위를 확인하고 '
              '우리 조직에 적용할 조건을 점검하세요.'),
    'description': '재택근무 생산성과 협업 도구 도입률을 실제 공개 자료로 정리한 영상입니다.',
    'tags': ['재택근무', '생산성', '원격근무', '협업도구', '통계'],
}


def _script(project='p1', task='t1'):
    return {'id': 'script1', 'project_id': project, 'task_id': task,
            'team': 'T1', 'agent': 'T1-2', 'topic': '재택근무 생산성',
            'dossier_id': 'd1', 'title': SCRIPT_RESULT['title'],
            'total_seconds': 40.0, 'citations': [1, 2],
            'tags': SCRIPT_RESULT['tags'], 'description': '설명',
            'status': 'SCRIPT_READY', 'created_at': 1.0,
            'scenes': [
                {'index': 0, 'kind': 'hook', 'start': 0.0, 'duration': 6.0,
                 'heading': '재택근무 생산성',
                 'narration': SCRIPT_RESULT['hook'], 'citation': 1},
                {'index': 1, 'kind': 'point', 'start': 6.0, 'duration': 14.0,
                 'heading': '집중 시간의 변화',
                 'narration': SCRIPT_RESULT['scenes'][0]['narration'], 'citation': 1},
                {'index': 2, 'kind': 'point', 'start': 20.0, 'duration': 14.0,
                 'heading': '협업 도구와 회의',
                 'narration': SCRIPT_RESULT['scenes'][1]['narration'], 'citation': 2},
                {'index': 3, 'kind': 'point', 'start': 34.0, 'duration': 10.0,
                 'heading': '직무별 차이',
                 'narration': SCRIPT_RESULT['scenes'][2]['narration'], 'citation': 1},
                {'index': 4, 'kind': 'outro', 'start': 44.0, 'duration': 6.0,
                 'heading': '정리', 'narration': SCRIPT_RESULT['outro'], 'citation': None},
            ]}


class ScriptValidationTests(unittest.TestCase):
    def test_duration_plan_uses_the_measured_korean_tts_rate(self):
        plan = youtube_studio._duration_plan(55)
        self.assertEqual(plan['points'], 3)
        self.assertTrue(75 <= plan['total_words'] <= 90, plan)
        self.assertTrue(18 <= plan['per_scene'] <= 26, plan)
        # 55 words at the measured 1.55 words/s is ~35.5s, not 21s (2.6 words/s).
        self.assertTrue(34 <= youtube_studio._estimate_seconds(' '.join(['단어'] * 55)) <= 37)

    def test_ungrounded_hook_is_rejected_before_rendering(self):
        # The 55s retry: an MP4 at 55.03s still failed T4 because the hook shared
        # no term with its cited source. The writer must be told to fix that.
        ungrounded = json.loads(json.dumps(SCRIPT_RESULT))
        ungrounded['hook'] = '오늘은 날씨가 정말 좋네요 여러분 즐거운 하루 보내세요'
        failures = youtube_studio._script_failures(ungrounded, SOURCES, '재택근무 생산성')
        self.assertTrue(any('0번 장면(도입)' in item for item in failures), failures)

    def test_script_that_would_overshoot_after_rendering_is_rejected(self):
        # Real 55s run: 93 words of narration passed the audio gate (59.98s) but
        # the 5 x 0.45s scene padding made the MP4 62.19s and T4 rejected it.
        failures = youtube_studio._script_failures(
            SCRIPT_RESULT, SOURCES, '재택근무 생산성', target_seconds=55)
        self.assertTrue(any('예상 영상 길이' in item for item in failures), failures)

    def test_short_duration_plan_has_enough_words_for_real_tts(self):
        plan = youtube_studio._duration_plan(40)
        self.assertEqual(plan['points'], 2)
        self.assertTrue(55 <= plan['total_words'] <= 65, plan)

    def test_grounded_script_passes_validation(self):
        self.assertEqual(youtube_studio._script_failures(SCRIPT_RESULT, SOURCES,
                                                         '재택근무 생산성'), [])

    def test_writer_is_told_the_topic_gate_it_is_checked_against(self):
        # Two real runs wrote a script whose title/hook/description never
        # contained the topic, so the gate rejected work the prompt never asked
        # for. The prompt must state the requirement the check enforces.
        self.assertIn('주제 문자열을 글자 그대로 포함', youtube_studio.WRITER_SYSTEM)

    def test_runtime_drives_scene_count_instead_of_a_fixed_three(self):
        self.assertEqual(youtube_studio._duration_plan(55)['points'], 3)
        long_plan = youtube_studio._duration_plan(95)
        self.assertGreaterEqual(long_plan['points'], 5)
        self.assertGreater(long_plan['total_words'], youtube_studio._duration_plan(55)['total_words'])
        failures = youtube_studio._script_failures(
            SCRIPT_RESULT, SOURCES, '재택근무 생산성', target_seconds=95)
        self.assertTrue(any('장면은' in item for item in failures))

    def test_vertical_and_horizontal_sizes_are_supported(self):
        self.assertEqual(youtube_studio._aspect_size('16:9'), (1280, 720))
        self.assertEqual(youtube_studio._aspect_size('9:16'), (1080, 1920))
        with self.assertRaises(Blocked):
            youtube_studio._aspect_size('4:3')

    def test_fabricated_number_is_rejected(self):
        broken = json.loads(json.dumps(SCRIPT_RESULT))
        broken['scenes'][0]['narration'] += ' 생산성은 87% 올랐습니다.'
        failures = youtube_studio._script_failures(broken, SOURCES, '재택근무 생산성')
        self.assertTrue(any('수치' in item for item in failures))

    def test_single_source_and_placeholder_are_rejected(self):
        broken = json.loads(json.dumps(SCRIPT_RESULT))
        broken['scenes'][1]['citation'] = 1
        broken['outro'] = 'TODO: 확인 필요'
        failures = youtube_studio._script_failures(broken, SOURCES, '재택근무 생산성')
        self.assertTrue(any('출처가' in item for item in failures))
        self.assertTrue(any('자리표시자' in item for item in failures))

    def test_only_the_short_scene_is_rewritten_with_an_exact_target(self):
        # User UAT: one 17-word scene failed the 60s script through three full
        # rewrites. Only that scene is rewritten and the rest is reused.
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        store = Store(Path(temp.name) / 'state')
        self.addCleanup(store.close)
        result = json.loads(json.dumps(SCRIPT_RESULT))
        result['scenes'][0]['narration'] = '짧은 문장입니다.'
        fixed_scene = SCRIPT_RESULT['scenes'][0]['narration']
        with mock.patch('nexus.local_ai.chat_json', return_value={'scenes': [
                {'index': 1, 'narration': fixed_scene}]}) as call:
            repaired = youtube_studio._repair_scene_texts(
                store, task_id='t1', model='qwen3:8b', result=result,
                sources=SOURCES, topic='재택근무 생산성', target_seconds=60,
                failures=['1번 장면 분량 3단어 (목표 18~32)'])
        self.assertIsNotNone(repaired)
        self.assertEqual(repaired['scenes'][0]['narration'], fixed_scene)
        self.assertEqual(repaired['scenes'][1:], result['scenes'][1:])
        self.assertEqual(call.call_count, 1)
        event = store.db.execute(
            "SELECT data FROM events WHERE task='t1' "
            "AND kind='t1_youtube_scene_repair'").fetchone()
        self.assertEqual(json.loads(event[0])['repaired'], 1)

    def test_scene_repair_retries_until_the_scene_reaches_the_range(self):
        # 35-minute live run (2026-12-06): all ten scene repairs recorded
        # `repaired: 0`; the 8B model returns 12~17 words when asked for 24, so
        # one round was never enough. A second round must re-ask only the scene
        # that is still short and keep the accepted range unchanged.
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        store = Store(Path(temp.name) / 'state')
        self.addCleanup(store.close)
        result = json.loads(json.dumps(SCRIPT_RESULT))
        result['scenes'][0]['narration'] = '짧은 문장입니다.'
        fixed_scene = SCRIPT_RESULT['scenes'][0]['narration']
        replies = [{'scenes': [{'index': 1, 'narration': '아직 짧은 문장입니다.'}]},
                   {'scenes': [{'index': 1, 'narration': fixed_scene}]}]
        with mock.patch('nexus.local_ai.chat_json', side_effect=replies) as call:
            repaired = youtube_studio._repair_scene_texts(
                store, task_id='t1', model='qwen3:8b', result=result,
                sources=SOURCES, topic='재택근무 생산성', target_seconds=60,
                failures=['1번 장면 분량 3단어 (목표 18~32)'])
        self.assertIsNotNone(repaired)
        self.assertEqual(repaired['scenes'][0]['narration'], fixed_scene)
        self.assertEqual(call.call_count, 2)
        rounds = [json.loads(row[0]) for row in store.db.execute(
            "SELECT data FROM events WHERE task='t1' "
            "AND kind='t1_youtube_scene_repair' ORDER BY seq")]
        self.assertEqual([row['repaired'] for row in rounds], [0, 1])

    def test_scene_repair_completes_a_short_scene_only_with_source_sentences(self):
        # The accepted range is never lowered. The 8B model kept returning
        # 12~24 words, so a short scene is completed with further real sentences
        # from its own cited source, and the result must pass the same range.
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        store = Store(Path(temp.name) / 'state')
        self.addCleanup(store.close)
        result = json.loads(json.dumps(SCRIPT_RESULT))
        result['scenes'][0]['narration'] = '짧은 문장입니다.'
        short = {'scenes': [{'index': 1, 'narration': '열네 단어 정도로 쓴 짧은 문장입니다.'}]}
        with mock.patch('nexus.local_ai.chat_json', return_value=short):
            repaired = youtube_studio._repair_scene_texts(
                store, task_id='t1', model='qwen3:8b', result=result,
                sources=SOURCES, topic='재택근무 생산성', target_seconds=60,
                failures=['1번 장면 분량 3단어 (목표 18~32)'])
        self.assertIsNotNone(repaired)
        text = repaired['scenes'][0]['narration']
        words = len(text.split())
        self.assertGreaterEqual(words, 18)
        self.assertLessEqual(words, 32)
        source = next(row for row in SOURCES if row['citation'] == 1)['content']
        appended = [row for row in youtube_studio._source_sentences(source)
                    if row in text]
        self.assertTrue(appended, 'source sentences must actually be used')
        for sentence in appended:
            self.assertIn(sentence, source)

    def test_scene_repair_still_refuses_when_no_source_can_complete_it(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        store = Store(Path(temp.name) / 'state')
        self.addCleanup(store.close)
        result = json.loads(json.dumps(SCRIPT_RESULT))
        result['scenes'][0]['narration'] = '짧은 문장입니다.'
        short = {'scenes': [{'index': 1, 'narration': '열네 단어 정도로 쓴 짧은 문장입니다.'}]}
        with mock.patch('nexus.local_ai.chat_json', return_value=short):
            repaired = youtube_studio._repair_scene_texts(
                store, task_id='t1', model='qwen3:8b', result=result,
                sources=[{'citation': 1, 'content': '짧은 원문입니다.'}],
                topic='재택근무 생산성', target_seconds=60,
                failures=['1번 장면 분량 3단어 (목표 18~32)'])
        self.assertIsNone(repaired)

    def test_local_server_failure_is_not_reported_as_a_truncated_script(self):
        # A refused local server used to be caught as a truncated script and
        # retried three times, hiding the real cause. It must stop the task
        # with the transport reason after exactly one call.
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        store = Store(Path(temp.name) / 'state')
        self.addCleanup(store.close)
        dossier = {'status': 'RESEARCH_VERIFIED', 'project_id': 'p1',
                   'task_id': 't1', 'sources': SOURCES}
        failure = InfrastructureError('로컬 AI 서버 연결 거부: Start-Local-AI.cmd로 시작하세요')
        with mock.patch('nexus.local_ai.chat_json', side_effect=failure) as call:
            with self.assertRaises(InfrastructureError) as caught:
                youtube_studio.write_script(
                    store, project_id='p1', task_id='t1',
                    topic='재택근무 생산성', dossier=dossier, target_seconds=60)
        self.assertIn('연결 거부', str(caught.exception))
        self.assertEqual(call.call_count, 1)
        event = store.db.execute(
            "SELECT data FROM events WHERE task='t1' "
            "AND kind='t1_youtube_script_infrastructure'").fetchone()
        self.assertIsNotNone(event)

    def test_web_research_records_real_source_identity(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        store = Store(Path(temp.name) / 'state')
        self.addCleanup(store.close)

        def search(query, *, limit=5):
            host = 'example1.com' if '생산성' in query else 'example2.com'
            return [{'title': '재택근무 연구', 'url': f'https://{host}/a', 'engine': 'fake'}]

        def fetch(url):
            # A real article has several distinct sentences; a single repeated
            # fragment is the navigation-page shape the collector now rejects.
            if 'example1' in url:
                body = ('재택근무 생산성 연구에 따르면 집중 시간이 늘어난 직원이 많았다. '
                        '연구팀은 38개 기업의 20~45세 직원 1200명을 대상으로 설문을 진행했다. '
                        '응답자의 절반 이상이 출퇴근 시간이 줄어 집중이 쉬워졌다고 답했다. '
                        '반면 동료와의 협업이 어려워졌다는 응답도 30%가량 있었다. '
                        '보고서는 재택근무가 업무 만족도에 미치는 영향을 정리했다. '
                        '연구팀은 주 2회 대면 회의를 병행할 것을 권고했다. '
                        '재택근무 기간이 길수록 업무 경계가 흐려진다는 응답도 있었다. '
                        '생산성 변화는 직무에 따라 다르게 나타났다. '
                        '개발 직군은 집중 업무 시간이 늘었다고 답한 비율이 높았다. '
                        '연구팀은 후속 조사에서 장기 근무자를 추적할 계획이다. '
                        '설문은 익명으로 진행되었고 응답률은 78%로 집계되었다. '
                        '재택근무를 하지 않는 직원과 비교해 집중 시간 차이도 측정했다. '
                        '보고서는 업무 시간 기록과 설문 응답을 함께 분석했다. ')
            else:
                body = ('재택근무 환경의 원격 협업 도구 사용 시간을 조사했다. '
                        '조사에 참여한 팀은 주 2회 원격 근무를 유지했다. '
                        '화상회의 시간은 하루 평균 1시간 40분으로 나타났다. '
                        '문서 협업 도구 사용량은 대면 근무 때보다 두 배 늘었다. '
                        '보고서는 협업 도구가 재택근무 의사소통에 미치는 영향을 분석했다. '
                        '응답자들은 알림이 늘어 집중이 끊긴다고 답했다. '
                        '재택근무 팀은 업무 시작과 종료 시간을 정해 두는 경우가 많았다. '
                        '조사는 국내 기업 24곳의 협업 로그를 함께 분석했다. '
                        '원격 근무 비중이 높은 팀일수록 문서 기반 소통이 늘었다. '
                        '보고서는 도구 도입보다 업무 규칙 합의가 먼저라고 지적했다. '
                        '조사 기간은 6개월이었고 참여 팀은 모두 18개였다. '
                        '도구 사용 로그와 설문 응답을 함께 비교해 분석했다. '
                        '보고서는 재택근무 규칙을 문서로 남길 것을 권했다. ')
            return {'title': '재택근무 연구', 'url': url, 'content': body,
                    'content_sha256': hashlib.sha256(body.encode()).hexdigest(),
                    'published_at': '2025-11-01'}

        dossier = youtube_studio.research_topic_web(
            store, project_id='p1', task_id='t1', topic='재택근무 생산성',
            queries=['재택근무 생산성', '원격근무 통계'],
            search_fn=search, fetch_fn=fetch, max_sources=2)
        self.assertEqual(dossier['source_count'], 2)
        self.assertEqual(dossier['origin'], 'live_web')
        source = dossier['sources'][0]
        self.assertIn('content_sha256', source)
        self.assertNotEqual(dossier['sources'][0]['url'], dossier['sources'][1]['url'])
        self.assertIn('fetched_at', source)
        self.assertEqual(source['published_at'], '2025-11-01')


@unittest.skipUnless(os.environ.get('NEXUS_MEDIA_TESTS') == '1',
                     'explicit local media integration')
class MediaPipelineTests(unittest.TestCase):
    """실제 SAPI 음성 + FFmpeg MP4 + 자막 + 썸네일 + T5/T4 검증."""

    def setUp(self):
        self.store_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.store_tmp.cleanup)
        self.store = Store(Path(self.store_tmp.name) / 'state')
        self.addCleanup(self.store.close)
        self.work = Path(self.store_tmp.name) / 'work'
        self.work.mkdir()
        self.dossier = {'id': 'd1', 'project_id': 'p1', 'task_id': 't1',
                        'topic': '재택근무 생산성', 'keyword': '재택근무 생산성',
                        'status': 'RESEARCH_VERIFIED', 'origin': 'live_web',
                        'sources': SOURCES, 'source_count': len(SOURCES)}

    def test_real_voice_video_subtitles_thumbnail_package_and_review(self):
        script = _script()
        narration = youtube_studio.synthesize_narration(
            self.store, project_id='p1', task_id='t1', workspace_root=self.work,
            script=script)
        self.assertEqual(len(narration['tracks']), 5)
        self.assertGreater(narration['total_seconds'], 3)
        for track in narration['tracks']:
            self.assertTrue((self.work / track['path']).is_file())
            self.assertGreater(track['mean_volume_db'], -45.0)
        video = youtube_studio.compose_video(
            self.store, project_id='p1', task_id='t1', workspace_root=self.work,
            script=script, narration=narration)
        self.assertTrue((self.work / video['path']).is_file())
        self.assertTrue(video['has_audio'])
        self.assertGreaterEqual(video['subtitles']['cues'], 5)
        thumbnail = youtube_studio.make_thumbnail(
            self.store, project_id='p1', task_id='t1', workspace_root=self.work,
            script=script, video=video)
        self.assertGreater(thumbnail['korean_glyphs'], 5)
        package = youtube_studio.build_package(
            self.store, project_id='p1', task_id='t1', workspace_root=self.work,
            script=script, video=video, narration=narration, thumbnail=thumbnail,
            dossier=self.dossier)
        self.assertFalse(json.loads((self.work / package['json_path']).read_text(
            encoding='utf-8'))['uploaded'])
        tested = youtube_studio.verify_package(
            self.store, project_id='p1', task_id='t1', workspace_root=self.work,
            video=video, narration=narration, thumbnail=thumbnail, package=package)
        self.assertTrue(tested['streams']['audio'])
        self.assertGreaterEqual(len(tested['frames']), 2)
        review = youtube_studio.review_package(
            self.store, project_id='p1', task_id='t1', workspace_root=self.work,
            script=script, video=video, narration=narration, package=package,
            dossier=self.dossier)
        self.assertTrue(review['passed'])
        self.assertGreaterEqual(review['audio_tracks'], 5)


class DurationFitTests(unittest.TestCase):
    """The last-resort trim keeps the same tolerance and invents nothing."""

    @staticmethod
    def script(words_per_scene):
        return {'target_seconds': 60, 'scenes': [
            {'index': index, 'kind': 'hook' if index == 0 else 'point',
             'citation': 1,
             'narration': ' '.join(['문장입니다.'] * words_per_scene)}
            for index in range(5)]}

    def test_long_script_is_trimmed_into_the_measured_budget(self):
        # 5 scenes x 30 one-word sentences = 150 words; the 60s plan allows ~89.
        fitted = youtube_studio._fit_duration(self.script(30), 60)
        self.assertIsNotNone(fitted)
        low = youtube_studio._scene_word_targets(60)[0]
        total = sum(len(scene['narration'].split()) for scene in fitted['scenes'])
        plan = youtube_studio._duration_plan(60)
        self.assertLess(total, 150)
        self.assertGreaterEqual(total, 0.75 * plan['total_words'])
        for scene in fitted['scenes']:
            self.assertGreaterEqual(len(scene['narration'].split()), low)
            self.assertTrue(scene['narration'].endswith('.'))

    def test_script_inside_the_budget_is_not_touched(self):
        self.assertIsNone(youtube_studio._fit_duration(self.script(15), 60))

    def test_single_sentence_scenes_are_not_truncated(self):
        script = {'target_seconds': 60, 'scenes': [
            {'index': index, 'kind': 'point', 'citation': 1,
             'narration': ' '.join(['단어'] * 40) + '.'}
            for index in range(5)]}
        self.assertIsNone(youtube_studio._fit_duration(script, 60))


if __name__ == '__main__':
    unittest.main()
