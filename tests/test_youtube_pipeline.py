"""P1-3: T1 출처 기반 유튜브 대본·실제 MP4 제작·T4 독립 검수 테스트."""
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nexus.business import (
    YOUTUBE_FONTS, produce_youtube_script, produce_youtube_video,
    research_youtube_topic, review_youtube_video, run_youtube_workflow,
    verify_youtube_video,
)
from nexus.state import Blocked, Store
from tests.test_blog_publishing import _sources

TOPIC = '인공지능'
HAVE_FFMPEG = bool(shutil.which('ffmpeg') and shutil.which('ffprobe'))
HAVE_FONT = any(Path(path).is_file() for path in YOUTUBE_FONTS)


class YouTubeResearchAndScriptTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(self.temp.name)
        self.work = Path(self.temp.name) / 'work'
        self.work.mkdir()

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_research_and_script_structure(self):
        dossier = research_youtube_topic(self.store, project_id='p1', task_id='t1',
                                         topic=TOPIC, sources=_sources())
        self.assertEqual(dossier['status'], 'RESEARCH_VERIFIED')
        script = produce_youtube_script(self.store, project_id='p1', task_id='t1',
                                        topic=TOPIC, dossier=dossier)
        self.assertEqual(script['status'], 'SCRIPT_READY')
        self.assertEqual(script['citations'], [1, 2, 3])
        kinds = [scene['kind'] for scene in script['scenes']]
        self.assertEqual(kinds[0], 'hook')
        self.assertEqual(kinds[-1], 'outro')
        self.assertEqual(kinds.count('point'), 3)
        starts = [scene['start'] for scene in script['scenes']]
        self.assertEqual(starts, sorted(starts))
        self.assertGreaterEqual(script['total_seconds'], 20)
        for row in dossier['sources']:
            self.assertIn(row['url'], script['description'])

    def test_script_requires_matching_researched_dossier(self):
        dossier = research_youtube_topic(self.store, project_id='p1', task_id='t1',
                                         topic=TOPIC, sources=_sources())
        with self.assertRaises(Blocked):
            produce_youtube_script(self.store, project_id='other', task_id='t1',
                                   topic=TOPIC, dossier=dossier)
        with self.assertRaises(Blocked):
            produce_youtube_script(self.store, project_id='p1', task_id='t1',
                                   topic=TOPIC, dossier={'status': 'RESEARCH_VERIFIED'})
        with self.assertRaises(Blocked):
            research_youtube_topic(self.store, project_id='p1', task_id='t1',
                                   topic=TOPIC, sources=_sources()[:1])

    def test_wrong_team_and_stop_are_rejected(self):
        dossier = research_youtube_topic(self.store, project_id='p1', task_id='t1',
                                         topic=TOPIC, sources=_sources())
        with self.assertRaises(Blocked):
            produce_youtube_script(self.store, project_id='p1', task_id='t1',
                                   topic=TOPIC, dossier=dossier, agent_id='T3-3')
        self.store.stop()
        with self.assertRaises(Blocked):
            research_youtube_topic(self.store, project_id='p1', task_id='t1',
                                   topic=TOPIC, sources=_sources())

    def test_missing_ffmpeg_fails_closed(self):
        dossier = research_youtube_topic(self.store, project_id='p1', task_id='t1',
                                         topic=TOPIC, sources=_sources())
        script = produce_youtube_script(self.store, project_id='p1', task_id='t1',
                                        topic=TOPIC, dossier=dossier)
        with patch('nexus.business.shutil.which', return_value=None):
            with self.assertRaises(Blocked):
                produce_youtube_video(self.store, project_id='p1', task_id='t1',
                                      workspace_root=self.work, script=script)


@unittest.skipUnless(HAVE_FFMPEG and HAVE_FONT, 'local ffmpeg/ffprobe and CJK font required')
class YouTubeVideoTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(self.temp.name)
        self.work = Path(self.temp.name) / 'work'
        self.work.mkdir()
        self.dossier = research_youtube_topic(self.store, project_id='p1', task_id='t1',
                                              topic=TOPIC, sources=_sources())
        self.script = produce_youtube_script(self.store, project_id='p1', task_id='t1',
                                             topic=TOPIC, dossier=self.dossier)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_real_mp4_and_review(self):
        video = produce_youtube_video(self.store, project_id='p1', task_id='t1',
                                      workspace_root=self.work, script=self.script,
                                      seconds_per_scene=1)
        self.assertEqual(video['status'], 'VIDEO_READY')
        target = self.work / video['path']
        self.assertTrue(target.is_file())
        self.assertGreater(target.stat().st_size, 1000)
        self.assertTrue(video['path'].endswith('.mp4'))
        self.assertGreaterEqual(video['duration_seconds'], 1.0)
        self.assertEqual(video['scenes'], len(self.script['scenes']))
        tested = verify_youtube_video(self.store, project_id='p1', task_id='t1',
                                      video_path=video['path'], workspace_root=self.work,
                                      expected_duration=video['expected_duration_seconds'])
        self.assertTrue(tested['video_stream'])
        self.assertEqual(tested['sha256'], video['sha256'])
        with self.assertRaises(Blocked):
            verify_youtube_video(self.store, project_id='p1', task_id='t1',
                                 video_path=video['path'], workspace_root=self.work,
                                 expected_duration=video['expected_duration_seconds'] + 30)
        review = review_youtube_video(self.store, project_id='p1', task_id='t1',
                                      video_path=video['path'], workspace_root=self.work,
                                      script=self.script,
                                      expected_duration=video['expected_duration_seconds'],
                                      timing_override=True)
        self.assertTrue(review['passed'])
        self.assertEqual(review['citations'], [1, 2, 3])
        self.assertAlmostEqual(review['duration_seconds'], video['duration_seconds'], places=1)

    def test_review_rejects_missing_video_and_broken_script(self):
        video = produce_youtube_video(self.store, project_id='p1', task_id='t1',
                                      workspace_root=self.work, script=self.script,
                                      seconds_per_scene=1)
        with self.assertRaises(Blocked):
            review_youtube_video(self.store, project_id='p1', task_id='t1',
                                 video_path='video/missing.mp4', workspace_root=self.work,
                                 script=self.script,
                                 expected_duration=video['expected_duration_seconds'],
                                 timing_override=True)
        broken = dict(self.script, description='출처 없음')
        with self.assertRaises(Blocked):
            review_youtube_video(self.store, project_id='p1', task_id='t1',
                                 video_path=video['path'], workspace_root=self.work,
                                 script=broken,
                                 expected_duration=video['expected_duration_seconds'],
                                 timing_override=True)

    def test_full_workflow_records_handoffs_and_growth(self):
        result = run_youtube_workflow(self.store, project_id='p1', task_id='t1',
                                      topic=TOPIC, sources=_sources(),
                                      workspace_root=self.work, seconds_per_scene=1)
        self.assertEqual(result['status'], 'VIDEO_READY_FOR_HUMAN_REVIEW')
        self.assertFalse(result['publish_started'])
        self.assertTrue(result['requires_human_approval'])
        rows = [row for row in result['handoffs'].values() if isinstance(row, dict)]
        self.assertEqual([(row['from_team'], row['to_team']) for row in rows],
                         [('T1', 'T5'), ('T5', 'T4')])
        self.assertTrue(all(row['status'] == 'COMPLETED' for row in rows))
        self.assertEqual(result['growth']['status'], 'CANDIDATE')
        self.assertEqual(result['growth']['team_id'], 'T1')
        self.assertTrue((self.work / result['video']['path']).is_file())
        self.assertEqual(result['t5_verification']['sha256'], result['video']['sha256'])
        self.assertTrue(result['t5_verification']['passed'])


if __name__ == '__main__':
    unittest.main()
