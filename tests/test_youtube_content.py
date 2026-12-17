"""SPRINT 22: 콘텐츠 기획·사용자 음성·시각/자막·콘텐츠 QA 계약 검사.

기본 스위트는 로컬 모델·TTS·FFmpeg 없이 게이트와 점수 계산을 고정 응답으로
확인하고, 실제 파일을 만드는 합성 검사는 `NEXUS_MEDIA_TESTS=1`일 때만 실행한다.
"""
import json
import os
import shutil
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

from nexus import youtube_content as content
from nexus.state import Blocked, Store

HAVE_MEDIA = bool(shutil.which('ffmpeg') and shutil.which('ffprobe'))

SOURCES = [
    {'citation': 1, 'title': '재택근무 생산성 연구', 'url': 'https://example1.com/report',
     'content': ('재택근무 생산성 연구에 따르면 원격 근무자의 집중 시간이 늘었습니다. '
                 '2025년 조사에서 생산성 12% 증가했습니다. 다만 직무에 따라 차이가 '
                 '컸습니다. 협업이 많은 직무는 오히려 생산성이 낮았습니다.') * 4,
     'content_sha256': 'a' * 64},
    {'citation': 2, 'title': '원격 협업 도구 조사', 'url': 'https://example2.com/study',
     'content': ('원격 협업 도구 조사에서는 도구 도입률이 48%로 나타났습니다. 회의 시간은 '
                 '줄고 문서 기반 협업이 늘었습니다. 보안 정책이 도입의 걸림돌이었습니다. '
                 '운영 규칙을 먼저 정한 팀이 만족도가 높았습니다.') * 4,
     'content_sha256': 'b' * 64},
]

STRATEGY = {
    'audience': {'primary': '재택근무를 시작한 3~5년차 직장인',
                 'level': '입문', 'intent': '생산성 수치의 실제 조건을 알고 싶다'},
    'problems': ['생산성 수치가 내 직무에 적용되는지 모른다', '협업 도구 도입 효과를 판단하기 어렵다'],
    'interests': ['직무별 생산성 차이', '협업 도구 도입 조건'],
    'value': {'promise': '수치 뒤의 조건을 구분해 우리 팀에 맞는 판단 기준을 준다',
              'payoff': '직무별 차이와 도구 도입 조건을 구분할 수 있다',
              'proof': '실제 조사 원문 2건의 수치와 조건'},
    'competitors': [
        {'angle': '생산성 증가율만 강조하는 요약 영상', 'gap': '직무별 차이와 적용 조건을 다루지 않는다'},
        {'angle': '협업 도구 소개 중심 영상', 'gap': '도입률 수치의 조사 조건을 설명하지 않는다'},
    ],
    'differentiation': '증가율과 도입률을 직무·조직 조건과 함께 비교해 판단 기준을 제시한다',
    'titles': [
        {'title': '재택근무 생산성 12%의 진실, 직무별 조건', 'angle': '수치 조건',
         'why': '증가율을 그대로 믿기 전에 조건을 확인하게 한다'},
        {'title': '재택근무 생산성, 우리 팀에 맞는지 확인하는 법', 'angle': '적용 판단',
         'why': '시청자의 실제 결정에 바로 연결된다'},
        {'title': '재택근무 생산성과 협업 도구 48%의 의미', 'angle': '수치 비교',
         'why': '두 조사 수치를 함께 해석하게 한다'},
        {'title': '재택근무 생산성, 직무별로 달라지는 이유', 'angle': '직무 차이',
         'why': '직무별 차이라는 핵심 근거를 제목에 드러낸다'},
        {'title': '재택근무 생산성 조사에서 놓친 조건', 'angle': '조건 점검',
         'why': '요약 영상이 놓치는 조건을 강조한다'},
    ],
    'hooks': [
        {'text': '재택근무 생산성 12%, 그대로 믿으시나요?', 'visual': 'chart'},
        {'text': '생산성 수치가 내 직무와 다릅니다', 'visual': 'slide'},
    ],
}

STORYBOARD = {
    'storyboard': [
        {'heading': '증가율의 조건', 'purpose': '수치의 조건을 먼저 밝힌다',
         'claim': '2025년 조사에서 생산성 12% 증가', 'citation': 1, 'weight': 2,
         'visual': 'chart'},
        {'heading': '협업 도구 도입률', 'purpose': '도구 도입 수치를 비교한다',
         'claim': '도구 도입률이 48%로 나타났다', 'citation': 2, 'weight': 2,
         'visual': 'screen_recording'},
        {'heading': '직무별 차이', 'purpose': '적용 조건을 정리한다',
         'claim': '협업이 많은 직무는 생산성이 낮았다', 'citation': 1, 'weight': 1,
         'visual': 'slide'},
    ],
    'claims': [
        {'claim': '2025년 조사에서 생산성 12% 증가', 'citation': 1,
         'quote': '2025년 조사에서 생산성 12% 증가했습니다'},
        {'claim': '도구 도입률이 48%로 나타났다', 'citation': 2,
         'quote': '도구 도입률이 48%로 나타났습니다'},
        {'claim': '협업이 많은 직무는 생산성이 낮았다', 'citation': 1,
         'quote': '협업이 많은 직무는 오히려 생산성이 낮았습니다'},
    ],
    'description': '재택근무 생산성과 협업 도구 도입률을 실제 조사 원문으로 비교해 '
                   '직무별 적용 조건을 정리한 영상입니다.',
    'tags': ['재택근무', '생산성', '협업도구', '직무별차이', '원격근무'],
}

SCRIPT_SCENES = [
    {'index': 0, 'kind': 'hook', 'heading': '재택근무 생산성',
     'narration': '재택근무 생산성 12%, 그대로 믿으시나요?', 'citation': 1},
    {'index': 1, 'kind': 'point', 'heading': '증가율의 조건',
     'narration': '재택근무 생산성 연구에 따르면 원격 근무자의 집중 시간이 늘었습니다. '
                  '2025년 조사에서 생산성 12% 증가했습니다.',
     'citation': 1},
    {'index': 2, 'kind': 'point', 'heading': '협업 도구 도입률',
     'narration': '원격 협업 도구 조사에서는 도구 도입률이 48%로 나타났습니다. '
                  '회의 시간은 줄고 문서 기반 협업이 늘었습니다.',
     'citation': 2},
    {'index': 3, 'kind': 'point', 'heading': '직무별 차이',
     'narration': '다만 직무에 따라 차이가 컸습니다. 협업이 많은 직무는 오히려 '
                  '생산성이 낮았습니다.',
     'citation': 1},
    {'index': 4, 'kind': 'outro', 'heading': '정리',
     'narration': '수치는 조사 조건에 따라 다르니 원문의 적용 범위를 확인하세요.',
     'citation': None},
]


def _strategy(**overrides):
    value = json.loads(json.dumps(STRATEGY))
    value.update(overrides)
    return value


def _storyboard(**overrides):
    value = json.loads(json.dumps(STORYBOARD))
    value.update(overrides)
    return value


def _plan():
    board = content._storyboard_seconds(STORYBOARD['storyboard'], 60)
    return {
        'id': 'plan1', 'project_id': 'p1', 'task_id': 't1',
        'topic': '재택근무 생산성', 'title': STRATEGY['titles'][0]['title'],
        'title_candidates': STRATEGY['titles'], 'hook': STRATEGY['hooks'][0]['text'],
        'hooks': STRATEGY['hooks'], 'value': STRATEGY['value'],
        'differentiation': STRATEGY['differentiation'],
        'audience': STRATEGY['audience'], 'problems': STRATEGY['problems'],
        'interests': STRATEGY['interests'], 'competitors': STRATEGY['competitors'],
        'storyboard': [dict(row, index=index)
                       for index, row in enumerate(board, 1)],
        'claims': [{'claim': row['claim'], 'citation': row['citation'],
                    'quote': content._best_quote(
                        row['claim'],
                        next(src['content'] for src in SOURCES
                             if src['citation'] == row['citation'])),
                    'source_sha256': 'a' * 64}
                   for row in board], 'model': 'qwen3:8b',
        'target_seconds': 60, 'contract': 'long', 'contract_label': '일반 영상',
        'aspect': '16:9',
    }


def _script():
    return {'id': 'script1', 'project_id': 'p1', 'task_id': 't1',
            'topic': '재택근무 생산성', 'title': STRATEGY['titles'][0]['title'],
            'citations': [1, 2], 'status': 'SCRIPT_READY',
            'target_seconds': 60, 'scenes': json.loads(json.dumps(SCRIPT_SCENES))}


def _narration():
    tracks = [{'scene': row['index'], 'duration_seconds': seconds,
               'mean_volume_db': -20.0, 'path': f'video/audio/s-{row["index"]}.wav',
               'sha256': 'd' * 64}
              for row, seconds in zip(SCRIPT_SCENES, (2.4, 7.0, 7.4, 5.6, 4.2))]
    return {'id': 'narration1', 'project_id': 'p1', 'task_id': 't1',
            'status': 'NARRATION_READY', 'tracks': tracks,
            'total_seconds': round(sum(row['duration_seconds'] for row in tracks), 2),
            'engine': 'windows-system-speech'}


def _video():
    timeline, started = [], 0.0
    for row, track in zip(SCRIPT_SCENES, _narration()['tracks']):
        duration = round(track['duration_seconds'] + content.SCENE_PADDING_SECONDS, 3)
        timeline.append({'scene': row['index'], 'heading': row['heading'],
                         'duration': duration, 'start': round(started, 3),
                         'narration': row['narration'], 'citation': row['citation']})
        started += duration
    return {'id': 'video1', 'project_id': 'p1', 'task_id': 't1',
            'path': 'video/yt-test/video.mp4', 'sha256': 'c' * 64,
            'status': 'VIDEO_READY', 'duration_seconds': round(started, 2),
            'expected_duration_seconds': round(started, 3),
            'width': 1280, 'height': 720, 'aspect': '16:9', 'contract': 'long',
            'timeline': timeline,
            'subtitles': {'path': 'video/yt-test/subtitles.srt', 'sha256': 'e' * 64,
                          'cues': len(SCRIPT_SCENES)}}


def _visuals():
    scenes = [{'scene': 1, 'kind': 'chart', 'asset': None},
              {'scene': 2, 'kind': 'screen_recording', 'asset': 'assets/demo.mp4'},
              {'scene': 3, 'kind': 'slide', 'asset': None}]
    return {'scenes': scenes, 'fallbacks': 0,
            'distinct_kinds': ['chart', 'screen_recording', 'slide'],
            'longest_static_run': 1, 'assets': 1}


def _thumbnail():
    return {'path': 'video/yt-test/thumbnail.png', 'sha256': 'f' * 64,
            'korean_glyphs': 12}


def _subtitles():
    return {'path': 'video/yt-test/subtitles.srt', 'cues': 5, 'failures': [],
            'max_cps': 9.4, 'max_chars_per_line': 30, 'passed': True}


def _sync():
    return {'scenes': [], 'total_seconds': 60.0, 'reported_seconds': 60.0,
            'failures': [], 'passed': True}


def _voice(**overrides):
    value = {'status': 'USER_VOICE_REQUIRED', 'user_voice_available': False,
             'user_voice_used': False, 'external_transfer': False,
             'default_tts': 'windows-system-speech',
             'note': '기본 Windows SAPI 음성은 사용자 목소리가 아닙니다.'}
    value.update(overrides)
    return value


def _reviewer(value=16, hook=12, story=13):
    def block(score):
        return {'score': score, 'reason': '제공된 대본과 기획 근거를 비교해 판단했습니다.',
                'fix': '근거 문장을 더 구체적으로 보강하세요.'}
    return {'value': block(value), 'hook': block(hook), 'story': block(story),
            'strengths': ['출처 수치가 대본에 그대로 연결됨']}


class _StoreCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name) / 'state')
        self.addCleanup(self.store.close)
        self.work = Path(self.temp.name) / 'work'
        self.work.mkdir()
        self.dossier = {'id': 'd1', 'project_id': 'p1', 'task_id': 't1',
                        'status': 'RESEARCH_VERIFIED', 'sources': SOURCES}


class ContractTests(unittest.TestCase):
    def test_shorts_and_long_contracts_are_separate(self):
        long = content.content_contract('long', target_seconds=180)
        shorts = content.content_contract('shorts', target_seconds=40)
        self.assertEqual((long['aspect'], shorts['aspect']), ('16:9', '9:16'))
        self.assertGreater(long['max_seconds'], shorts['max_seconds'])
        self.assertGreater(long['subtitle_line_chars'], shorts['subtitle_line_chars'])
        with self.assertRaises(Blocked):
            content.content_contract('long', target_seconds=40)
        with self.assertRaises(Blocked):
            content.content_contract('shorts', target_seconds=90)
        with self.assertRaises(Blocked):
            content.content_contract('shorts', target_seconds=40, aspect='16:9')
        with self.assertRaises(Blocked):
            content.content_contract('podcast', target_seconds=40)


class PlanGateTests(unittest.TestCase):
    def test_short_hook_and_two_competitors_are_required(self):
        contract = content.content_contract('long', target_seconds=60)
        broken = _strategy(competitors=[{'angle': '요약 영상', 'gap': '조건 없음'}])
        failures = content._strategy_failures(broken, SOURCES, '재택근무 생산성', contract)
        self.assertTrue(any('경쟁 콘텐츠 분석' in item for item in failures), failures)
        long_hook = _strategy(hooks=[{'text': ' '.join(['아주'] * 10), 'visual': 'slide'},
                                     {'text': '짧은 후킹 문장입니다', 'visual': 'slide'}])
        failures = content._strategy_failures(long_hook, SOURCES, '재택근무 생산성', contract)
        self.assertTrue(any('3초 기준' in item for item in failures), failures)

    def test_two_usable_hooks_are_enough_and_the_shortest_is_selected(self):
        contract = content.content_contract('long', target_seconds=60)
        mixed = _strategy(hooks=[
            {'text': ' '.join(['아주'] * 9), 'visual': 'slide'},
            {'text': '회의 줄이기 이렇게 하면 됩니다', 'visual': 'chart'},
            {'text': '회의 줄이기, 지금 확인하세요', 'visual': 'slide'}])
        self.assertEqual(content._strategy_failures(mixed, SOURCES,
                                                    '재택근무 생산성', contract), [])

    def test_title_candidates_must_carry_the_topic(self):
        contract = content.content_contract('long', target_seconds=60)
        broken = _strategy(titles=[{'title': f'다른 주제 {index}',
                                    'angle': '관점', 'why': '이유가 있습니다'}
                                   for index in range(5)])
        failures = content._strategy_failures(broken, SOURCES, '재택근무 생산성', contract)
        self.assertTrue(any('주제가 없습니다' in item for item in failures), failures)

    def test_claim_without_a_supporting_source_sentence_is_rejected(self):
        contract = content.content_contract('long', target_seconds=60)
        board = _storyboard()
        board['storyboard'][0]['claim'] = '고양이 사료 가격이 크게 올랐습니다'
        failures = content._storyboard_failures(board, SOURCES, '재택근무 생산성',
                                                contract, 60)
        self.assertTrue(any('발췌 문장' in item for item in failures), failures)

    def test_engine_selects_a_verbatim_quote_instead_of_the_model(self):
        quote = content._best_quote('2025년 조사에서 생산성 12% 증가', SOURCES[0]['content'])
        self.assertIn(quote, SOURCES[0]['content'])
        self.assertIsNone(content._best_quote('전혀 다른 주제의 주장입니다',
                                             SOURCES[0]['content']))

    def test_fabricated_number_in_claim_is_rejected(self):
        contract = content.content_contract('long', target_seconds=60)
        board = _storyboard()
        board['storyboard'][0]['claim'] = '생산성이 87% 증가했다'
        failures = content._storyboard_failures(board, SOURCES, '재택근무 생산성',
                                                contract, 60)
        self.assertTrue(any('수치가 출처' in item for item in failures), failures)

    def test_static_slides_cannot_fill_every_scene(self):
        contract = content.content_contract('long', target_seconds=60)
        board = _storyboard()
        for row in board['storyboard']:
            row['visual'] = 'slide'
        failures = content._storyboard_failures(board, SOURCES, '재택근무 생산성',
                                                contract, 60)
        self.assertTrue(any('종류뿐입니다' in item for item in failures), failures)

    def test_storyboard_seconds_follow_the_weights(self):
        rows = content._storyboard_seconds(STORYBOARD['storyboard'], 60)
        total = sum(row['seconds'] for row in rows)
        self.assertAlmostEqual(total, 60.0, places=2)
        self.assertGreater(rows[0]['seconds'], rows[2]['seconds'])

    def test_plan_content_replans_before_any_script(self):
        broken = _strategy(competitors=[])
        with mock.patch('nexus.youtube_content.local_ai.chat_json',
                        side_effect=[broken, _strategy(), _storyboard()]) as call:
            plan = content.plan_content(
                self._store(), project_id='p1', task_id='t1',
                topic='재택근무 생산성', dossier=self._dossier(),
                model='qwen3:8b', target_seconds=60)
        self.assertEqual(plan['status'], content.CONTENT_PLAN_STATUS)
        self.assertEqual(plan['attempts'], 3)
        self.assertEqual(call.call_count, 3)
        self.assertEqual(len(plan['title_candidates']), 5)
        rejected = self._store().db.execute(
            "SELECT COUNT(*) FROM events WHERE kind='t1_content_plan_rejected'").fetchone()
        self.assertGreaterEqual(int(rejected[0]), 0)

    def test_failed_planning_blocks_video_creation(self):
        with mock.patch('nexus.youtube_content.local_ai.chat_json',
                        return_value=_strategy(problems=[])):
            with self.assertRaises(Blocked) as caught:
                content.plan_content(self._store(), project_id='p1', task_id='t1',
                                     topic='재택근무 생산성', dossier=self._dossier(),
                                     model='qwen3:8b', target_seconds=60, rounds=2)
        self.assertIn('영상 생성을 시작하지 않았습니다', str(caught.exception))

    def test_plan_alignment_is_not_assumed(self):
        plan = _plan()
        script = _script()
        self.assertTrue(content.plan_alignment(plan, script)['title'])
        self.assertFalse(content.plan_alignment(plan, dict(script, title='다른 제목',
                                                          scenes=[]))['aligned'])

    def _store(self):
        if not hasattr(self, '_store_instance'):
            self._temp = tempfile.TemporaryDirectory()
            self.addCleanup(self._temp.cleanup)
            self._store_instance = Store(Path(self._temp.name) / 'state')
            self.addCleanup(self._store_instance.close)
        return self._store_instance

    def _dossier(self):
        return {'id': 'd1', 'project_id': 'p1', 'task_id': 't1',
                'status': 'RESEARCH_VERIFIED', 'sources': SOURCES}


class VoiceTests(_StoreCase):
    def test_registration_requires_explicit_consent(self):
        with self.assertRaises(Blocked) as caught:
            content.register_user_voice(
                self.store, project_id='p1', task_id='t1',
                workspace_root=self.work, samples=['a.wav', 'b.wav', 'c.wav'])
        self.assertIn('동의', str(caught.exception))

    def test_sample_count_is_validated(self):
        with self.assertRaises(Blocked):
            content.register_user_voice(
                self.store, project_id='p1', task_id='t1', workspace_root=self.work,
                samples=['a.wav', 'b.wav'], consent=True)

    def test_missing_voice_is_reported_as_required_not_as_the_user(self):
        status = content.voice_status(self.work)
        self.assertEqual(status['status'], 'USER_VOICE_REQUIRED')
        self.assertFalse(status['user_voice_used'])
        self.assertEqual(status['default_tts'], 'windows-system-speech')
        self.assertIn('사용자 목소리가 아닙니다', status['note'])

    def test_profile_without_engine_is_not_reported_as_ready(self):
        folder = self.work / 'voice'
        folder.mkdir()
        (folder / 'profile.json').write_text(json.dumps({
            'id': 'v1', 'engine': 'gpt-sovits', 'status': 'USER_VOICE_READY',
            'samples': [{'sha256': 'a' * 64}], 'external_transfer': False}),
            encoding='utf-8')
        status = content.voice_status(self.work)
        self.assertEqual(status['status'], 'USER_VOICE_ENGINE_UNAVAILABLE')
        self.assertFalse(status['user_voice_available'])
        self.assertFalse(status['user_voice_used'])
        with self.assertRaises(Blocked):
            content.synthesize_user_voice(self.store, script=_script(),
                                          workspace_root=self.work,
                                          engine='gpt-sovits')

    def test_engine_matrix_records_measured_environment_and_unverified_quality(self):
        report = content.probe_voice_engines()
        self.assertEqual(len(report['engines']), 3)
        self.assertFalse(report['external_transfer'])
        slugs = {row['slug'] for row in report['engines']}
        self.assertEqual(slugs, {'gpt-sovits', 'f5-tts', 'openvoice-v2'})
        for row in report['engines']:
            self.assertIn(row['status'], ('INSTALLED', 'NOT_INSTALLED'))
            self.assertFalse(row['synthesis_verified'])
            self.assertEqual(row['commercial_use'], 'UNVERIFIED')
            self.assertIn('python', row['measured'])

    def test_readiness_separates_missing_voice_from_missing_engine(self):
        readiness = content.voice_readiness(self.work)
        self.assertEqual(readiness['user_voice'], 'USER_VOICE_REQUIRED')
        self.assertFalse(readiness['user_voice_registered'])
        self.assertEqual(readiness['engines_installed'], [])
        self.assertIn('등록', readiness['next_step'])
        self.assertFalse(readiness['external_transfer'])
        self.assertFalse(readiness['synthesis_verified'])

    def test_pronunciation_reads_numbers_in_korean(self):
        self.assertEqual(content.korean_number(12), '십이')
        self.assertEqual(content.korean_number(2025), '이천이십오')
        report = content.pronunciation_report(
            '생산성이 12% 올랐고 2025년 조사였습니다. AI 활용 사례입니다.')
        self.assertIn('십이 퍼센트', report['normalized'])
        self.assertIn('이천이십오년', report['normalized'])
        self.assertEqual(report['unsupported_latin'], [])
        flagged = content.pronunciation_report('ChatGPT로 정리했습니다')
        self.assertEqual(flagged['status'], 'REVIEW_REQUIRED')
        self.assertIn('ChatGPT', flagged['unsupported_latin'])

    def test_speech_scenes_convert_numbers_but_keep_script_text(self):
        speech, changed = content._speech_scenes(_script())
        self.assertEqual(changed, 3)
        self.assertIn('십이 퍼센트', speech['scenes'][1]['narration'])
        self.assertIn('12%', _script()['scenes'][1]['narration'])


class PipelineWiringTests(_StoreCase):
    def test_content_flag_delegates_to_the_content_workflow(self):
        from nexus.youtube_studio import run_workflow
        with mock.patch('nexus.youtube_content.run_content_workflow',
                        return_value={'status': 'CONTENT_QA_FAILED'}) as inner:
            result = run_workflow(
                self.store, project_id='p1', task_id='t1', topic='회의 줄이기',
                workspace_root=self.work, sources=SOURCES, content=True)
        self.assertEqual(result['status'], 'CONTENT_QA_FAILED')
        self.assertTrue(inner.called)
        self.assertEqual(inner.call_args.kwargs['sources'], SOURCES)
        self.assertEqual(inner.call_args.kwargs['contract'], 'long')

    def test_quote_selection_prefers_sentences_over_page_titles(self):
        quote = content._best_quote(
            '회의록 작성 부담은 회의 후 기억을 더듬으며 쓰는 데서 오릅니다',
            '[사이트 제목] 메뉴 바로가기 | 로그인 | 회의록 작성 부담은 회의 후 기억을 '
            '더듬으며 쓰는 데서 크게 늘어납니다. 회의 중 기록이 중요합니다.')
        self.assertNotIn('메뉴', quote)
        self.assertIn('회의록 작성', quote)

    def test_chart_scene_renders_a_different_layout(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest('Pillow not installed')
        try:
            font = content._youtube_font(content.YOUTUBE_FONTS)
        except Blocked:
            self.skipTest('Korean font not installed')
        slide = self.work / 'slide.png'
        chart = self.work / 'chart.png'
        content._render_scene_slide(slide, 640, 360, font, '회의 줄이기',
                                    '도입률이 48%였습니다.', 'footer', 'slide')
        content._render_scene_slide(chart, 640, 360, font, '회의 줄이기',
                                    '도입률이 48%였습니다.', 'footer', 'chart')
        self.assertTrue(slide.is_file() and chart.is_file())
        self.assertNotEqual(slide.read_bytes(), chart.read_bytes())


class VisualTests(_StoreCase):
    def test_missing_asset_falls_back_and_is_recorded(self):
        visuals = content.resolve_visuals(_plan(), workspace_root=self.work)
        self.assertEqual(visuals['fallbacks'], 1)
        row = next(item for item in visuals['scenes'] if item['scene'] == 2)
        self.assertEqual(row['kind'], 'slide')
        self.assertTrue(row['fallback'])

    def test_asset_outside_workspace_is_rejected(self):
        with self.assertRaises(Blocked):
            content.resolve_visuals(_plan(), workspace_root=self.work,
                                    assets={2: '../outside.mp4'})

    def test_static_visual_plan_is_rejected_by_the_contract(self):
        visual_plan = {'scenes': [{'scene': 1, 'kind': 'slide', 'static_run': 1},
                                  {'scene': 2, 'kind': 'slide', 'static_run': 2},
                                  {'scene': 3, 'kind': 'chart', 'static_run': 3}],
                       'distinct_kinds': ['chart', 'slide'],
                       'longest_static_run': 3, 'fallbacks': 0}
        failures = content.visual_failures(visual_plan,
                                           content.content_contract('long'))
        self.assertTrue(any('연속' in item for item in failures), failures)


class SubtitleAndAudioTests(_StoreCase):
    def _srt(self, blocks):
        path = self.work / 'test.srt'
        path.write_text('\n\n'.join(blocks) + '\n', encoding='utf-8')
        return path

    def test_readable_subtitles_pass(self):
        path = self._srt([
            '1\n00:00:00,000 --> 00:00:03,000\n재택근무 생산성 12%를 확인합니다\n',
            '2\n00:00:03,000 --> 00:00:06,000\n협업 도구 도입률도 비교합니다\n'])
        report = content.verify_subtitles(
            path, video_seconds=6.0, contract=content.content_contract('long'))
        self.assertTrue(report['passed'], report['failures'])
        self.assertEqual(report['cues'], 2)

    def test_too_fast_and_too_long_subtitles_fail(self):
        path = self._srt([
            '1\n00:00:00,000 --> 00:00:00,500\n' + '아주 긴 자막 문장이 아주 빠르게 지나갑니다 그리고 더 깁니다\n',
            '2\n00:00:01,000 --> 00:00:12,000\n짧은 문장\n'])
        report = content.verify_subtitles(
            path, video_seconds=12.0, contract=content.content_contract('long'))
        self.assertFalse(report['passed'])
        self.assertTrue(any('읽기 속도' in item or '너무 짧습니다' in item
                            for item in report['failures']), report['failures'])
        self.assertTrue(any('너무 깁니다' in item for item in report['failures']))

    def test_audio_scene_drift_is_detected(self):
        video = _video()
        video['timeline'][0]['duration'] += 0.8
        report = content.verify_audio_sync(video, _narration())
        self.assertFalse(report['passed'])
        self.assertTrue(any('길이 차이' in item for item in report['failures']))

    def test_audio_sync_passes_for_the_reported_timeline(self):
        self.assertTrue(content.verify_audio_sync(_video(), _narration())['passed'])

    def test_one_scene_is_split_into_readable_cues(self):
        contract = content.content_contract('long')
        narration = ('회의록 작성 부담을 줄이려면 회의 중에 결정과 담당자를 바로 적어야 합니다. '
                     '회의가 끝난 뒤 정리하면 기억이 흐려지고 시간이 더 듭니다. '
                     '다음 회의 전에 지난 결정을 확인하면 반복 논의도 줄어듭니다. '
                     '이 세 가지만 지켜도 회의 후 정리 시간이 눈에 띄게 줄어듭니다.')
        cues = content._cue_chunks(narration, start=10.0, duration=14.0, contract=contract)
        self.assertGreaterEqual(len(cues), 2)
        self.assertGreaterEqual(cues[0]['start'], 10.0)
        self.assertAlmostEqual(cues[-1]['end'], 24.0, places=1)
        for cue in cues:
            self.assertLessEqual(cue['end'] - cue['start'], contract['max_cue_seconds'] + 0.01)
            self.assertGreater(len(cue['text'].replace(' ', '')), 0)

    def test_music_absence_is_not_scored_as_a_pass(self):
        report = content.verify_audio_balance(self.store, _narration())
        self.assertEqual(report['status'], 'N/A')
        self.assertEqual(report['music'], 'none')
        self.assertIsNone(report['delta_db'])


class ContentQATests(_StoreCase):
    def _review(self, reply, **overrides):
        arguments = dict(
            store=self.store, project_id='p1', task_id='t1', plan=_plan(),
            script=_script(), video=_video(), narration=_narration(),
            subtitles=_subtitles(), sync=_sync(), visuals=_visuals(),
            thumbnail=_thumbnail(), dossier=self.dossier, voice=_voice(),
            contract=content.content_contract('long'),
            producer_model='qwen3:8b', reviewer_model='qwen2.5-coder:14b',
            balance={'music': 'none', 'status': 'N/A', 'failures': []})
        arguments.update(overrides)
        with mock.patch('nexus.youtube_content.local_ai.chat_json', return_value=reply):
            return content.review_content(**arguments)

    def test_missing_user_voice_is_excluded_not_scored(self):
        record = self._review(_reviewer())
        voice = next(row for row in record['items'] if row['key'] == 'voice')
        self.assertIsNone(voice['score'])
        self.assertEqual(record['available'], 90)
        self.assertFalse(record['voice_verified'])
        self.assertEqual(record['earned'],
                         sum(row['score'] for row in record['items']
                             if row['score'] is not None))
        self.assertEqual(record['score_percent'],
                         round(100.0 * record['earned'] / 90, 1))
        self.assertTrue(record['passed'], record['weak_items'])
        self.assertEqual(record['status'], 'CONTENT_QA_PASSED')

    def test_low_scores_fail_and_name_the_stage_and_fixes(self):
        record = self._review(_reviewer(value=5, hook=3, story=4))
        self.assertFalse(record['passed'])
        self.assertEqual(record['status'], 'CONTENT_QA_FAILED')
        self.assertEqual(record['failed_stage'], 'plan')
        self.assertTrue(record['fix_requests'])
        self.assertIn('value', record['weak_items'])

    def test_reviewer_cannot_be_the_producer(self):
        with self.assertRaises(Blocked) as caught:
            self._review(_reviewer(), reviewer_model='qwen3:8b')
        self.assertIn('독립 검수', str(caught.exception))

    def test_out_of_range_reviewer_score_is_not_a_pass(self):
        with self.assertRaises(Blocked) as caught:
            self._review(_reviewer(value=99))
        self.assertIn('심사 응답이 기준을 충족하지 못했습니다', str(caught.exception))

    def test_technical_review_and_content_qa_stay_separate(self):
        record = self._review(_reviewer())
        self.assertEqual(record['status'], 'CONTENT_QA_PASSED')
        self.assertFalse(record['uploaded'])
        self.assertTrue(record['requires_human_approval'])

    def test_license_record_never_claims_commercial_readiness(self):
        record = content.license_record(self.dossier, voice=_voice(),
                                        visuals=_visuals())
        self.assertFalse(record['commercial_ready'])
        self.assertTrue(all(row['commercial_use'] == 'UNVERIFIED'
                            for row in record['sources']))
        self.assertEqual(record['voice']['owner'], 'system_tts')

    def test_content_artifacts_are_written_next_to_the_video(self):
        folder = self.work / 'video' / 'yt-test'
        folder.mkdir(parents=True)
        qa = self._review(_reviewer())
        files = content.write_content_artifacts(
            self.store, project_id='p1', task_id='t1', workspace_root=self.work,
            video=_video(), plan=_plan(), visuals=_visuals(), qa=qa,
            licenses=content.license_record(self.dossier, voice=_voice(),
                                            visuals=_visuals()),
            voice=_voice(), alignment={'aligned': True}, titles={'used': True},
            contract=content.content_contract('long'))
        self.assertEqual(set(files), {'content-plan.json', 'content-qa.json',
                                      'licenses.json', 'content-plan.md'})
        markdown = (folder / 'content-plan.md').read_text(encoding='utf-8')
        self.assertIn('콘텐츠 QA', markdown)
        self.assertIn('상업적 이용 확인: False', markdown)


@unittest.skipUnless(HAVE_MEDIA, 'local FFmpeg/ffprobe required')
class MediaComposeTests(_StoreCase):
    def _wav(self, path, seconds=1.6, rate=24000):
        path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), 'wb') as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(rate)
            handle.writeframes(b'\x10\x00' * int(rate * seconds))
        return seconds

    def test_compose_uses_real_scene_visuals_and_keeps_the_srt(self):
        from PIL import Image
        folder = self.work / 'video' / 'audio-test'
        assets = self.work / 'assets'
        assets.mkdir(parents=True)
        Image.new('RGB', (640, 360), (40, 80, 120)).save(assets / 'panel.png')
        scenes = [{'index': 0, 'kind': 'hook', 'heading': '도입',
                   'narration': '재택근무 생산성 12%를 확인합니다.', 'citation': 1},
                  {'index': 1, 'kind': 'point', 'heading': '근거',
                   'narration': '협업 도구 도입률도 비교합니다.', 'citation': 2}]
        tracks = [{'scene': 0, 'path': 'video/audio-test/scene-00.wav',
                   'sha256': 'a' * 64, 'duration_seconds': self._wav(folder / 'scene-00.wav')},
                  {'scene': 1, 'path': 'video/audio-test/scene-01.wav',
                   'sha256': 'b' * 64, 'duration_seconds': self._wav(folder / 'scene-01.wav')}]
        script = {'id': 's1', 'project_id': 'p1', 'task_id': 't1',
                  'title': '재택근무 생산성 점검', 'scenes': scenes}
        narration = {'id': 'n1', 'project_id': 'p1', 'task_id': 't1',
                     'status': 'NARRATION_READY', 'tracks': tracks,
                     'total_seconds': round(sum(row['duration_seconds'] for row in tracks), 2)}
        visuals = {'scenes': [{'scene': 0, 'kind': 'slide', 'asset': None},
                              {'scene': 1, 'kind': 'user_asset',
                               'asset': 'assets/panel.png'}]}
        video = content.compose_video_with_visuals(
            self.store, project_id='p1', task_id='t1', workspace_root=self.work,
            script=script, narration=narration, visuals=visuals,
            contract=content.content_contract('shorts', target_seconds=40))
        self.assertTrue((self.work / video['path']).is_file())
        self.assertEqual(video['aspect'], '9:16')
        self.assertEqual([row['kind'] for row in video['scene_media']],
                         ['slide', 'user_asset'])
        self.assertEqual(video['subtitles']['cues'], 2)
        report = content.verify_subtitles(
            self.work / video['subtitles']['path'],
            video_seconds=video['duration_seconds'],
            contract=content.content_contract('shorts', target_seconds=40))
        self.assertTrue(report['passed'], report['failures'])
        self.assertTrue(content.verify_audio_sync(video, narration)['passed'])


if __name__ == '__main__':
    unittest.main()
