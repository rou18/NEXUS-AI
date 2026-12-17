"""Sectioned T3 writing makes the real word target achievable without lowering it."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from nexus import blog_live
from nexus.state import Blocked, Store


class SectionedDraftTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / 'state')
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.store.close)

    def test_section_plan_only_reads_an_explicit_approved_method(self):
        self.assertEqual(blog_live._section_plan(None), 1)
        self.assertEqual(blog_live._section_plan('기본 규범만 사용'), 1)
        self.assertEqual(
            blog_live._section_plan('[분할 집필] 소제목 4개로 나누고 각 150단어 이상 쓴다.'),
            4)
        self.assertEqual(blog_live._section_plan('[분할 집필] 소제목 9개'), 9)
        self.assertEqual(blog_live._section_plan('[분할 집필] 소제목 13개'), 1)

    def test_long_default_draft_is_split_even_without_an_explicit_method(self):
        # The old single 3,000-token call stopped near 335/350 words; a normal
        # approved style guide must also trigger bounded sections.
        self.assertEqual(blog_live._section_plan('기본 집필 규범', 350), 5)
        self.assertEqual(blog_live._section_plan('기본 집필 규범', 600), 8)
        self.assertEqual(blog_live._section_plan(None, 350), 1)

    def test_four_sections_reach_six_hundred_words_with_citations(self):
        calls = []

        def fake(store, *, task_id, model, system, user, schema, max_tokens,
                 temperature, role):
            calls.append(role)
            if schema is blog_live.SECTION_SCHEMA:
                self.assertIn('이번 섹션', user)
                body = ' '.join(f'근거 있는 문장[{1 + len(calls) % 2}]입니다.' for _ in range(55))
                return {'heading': '섹션', 'body': body}
            return {'title': '재택근무 생산성 실무 가이드',
                    'meta_description': '재택근무 생산성을 높이는 실제 적용 방법과 한계를 정리했습니다.',
                    'checklist': ['우선순위 합의', '집중 시간 블록', '비동기 보고',
                                  '주간 회고']}

        with mock.patch.object(blog_live.local_ai, 'chat_json', side_effect=fake):
            title, meta, body, count = blog_live._sectioned_draft(
                self.store, task_id='t1', model='m', topic='재택근무 생산성',
                source_text='<untrusted_source id="1">근거</untrusted_source>',
                style_guide='[분할 집필] 소제목 4개',
                min_words=600, plan=4)
        self.assertEqual(count, 5)
        self.assertEqual(len(calls), 5)
        self.assertGreaterEqual(len(body.split()), 600)
        self.assertIn('## 체크리스트', body)
        self.assertTrue(title)
        self.assertTrue(meta)
        self.assertRegex(body, r'\[1\]')

    def test_short_section_is_retried_and_then_fails_closed(self):
        attempts = []

        def fake(store, *, task_id, model, system, user, schema, max_tokens,
                 temperature, role):
            attempts.append(1)
            return {'heading': '짧음', 'body': '두 단어'}

        with mock.patch.object(blog_live.local_ai, 'chat_json', side_effect=fake):
            with self.assertRaises(Blocked):
                blog_live._sectioned_draft(
                    self.store, task_id='t1', model='m', topic='주제',
                    source_text='근거', style_guide='', min_words=600, plan=4)
        self.assertEqual(len(attempts), 3)


if __name__ == '__main__':
    unittest.main()
