"""SPRINT 30R: source-date validation for live research and content QA.

The live pipeline stores a page's own date as `published_at`; the deterministic
reviewer used to look only at `date`, so a correctly cited draft was refused as
unsourced. A future publication date was also accepted. These tests exercise
the real functions, including the rejection paths.
"""
import unittest

from nexus import content_qa
from nexus.business import _blog_sources
from nexus.state import Blocked

TOPIC = '로컬 AI 영상 제작 동향'
REQUEST = TOPIC
URL = 'https://example.org/report'


def draft(date='2026-12-01', link=URL):
    body = ('로컬 AI 영상 제작 동향은 편집 시간을 줄이는 방향으로 움직이고 있다. [1] '
            '로컬 AI 영상 제작 동향을 다룬 공개 자료도 늘었다. ')
    return ('# 로컬 AI 영상 제작 동향\n\n'
            '## 핵심 배경\n\n'
            + body * 6
            + '\n\n## 확인된 내용\n\n'
            + body * 6
            + f'\n\n공개 자료는 {date}에 갱신되었다 [1].\n\n'
            '## 한계와 주의\n\n'
            + body * 6
            + f'\n\n원문은 {link} 에서 확인할 수 있다. [1]\n')


class ContentQaSourceDateTests(unittest.TestCase):
    def test_published_at_is_accepted_as_the_source_date(self):
        sources = [{'url': URL, 'published_at': '2026-12-01'}]
        result = content_qa.review(draft(), kind='blog', request=REQUEST,
                                   topic=TOPIC, sources=sources, today='2026-12-10')
        checks = {row['name']: row['ok'] for row in result['checks']}
        self.assertTrue(checks['links_verified'], result['checks'])
        self.assertTrue(checks['dates_sourced'], result['checks'])
        self.assertTrue(result['passed'], result['checks'])

    def test_date_field_still_works(self):
        sources = [{'url': URL, 'date': '2026-12-01'}]
        result = content_qa.review(draft(), kind='blog', request=REQUEST,
                                   topic=TOPIC, sources=sources, today='2026-12-10')
        self.assertTrue({row['name']: row['ok'] for row in result['checks']}['dates_sourced'])

    def test_iso_timestamp_source_date_matches_the_day(self):
        sources = [{'url': URL, 'published_at': '2026-12-01T09:30:00Z'}]
        result = content_qa.review(draft(), kind='blog', request=REQUEST,
                                   topic=TOPIC, sources=sources, today='2026-12-10')
        self.assertTrue({row['name']: row['ok'] for row in result['checks']}['dates_sourced'])

    def test_fake_link_and_wrong_date_are_still_rejected(self):
        sources = [{'url': 'https://real.example/a', 'published_at': '2026-11-20'}]
        text = draft(date='2026-11-30', link='https://not-real.example/fake')
        result = content_qa.review(text, kind='blog', request=REQUEST,
                                   topic=TOPIC, sources=sources, today='2026-12-10')
        failed = {row['name'] for row in result['checks'] if not row['ok']}
        self.assertFalse(result['passed'])
        self.assertIn('links_verified', failed)
        self.assertIn('dates_sourced', failed)


class SourceValidationTests(unittest.TestCase):
    def sources(self, *dates):
        return [{'title': '자료 %d' % (index + 1), 'url': 'https://example.org/%d' % (index + 1),
                 'snippet': '요약', **({'published_at': date} if date else {})}
                for index, date in enumerate(dates)]

    def test_future_publication_date_is_refused(self):
        with self.assertRaises(Blocked):
            _blog_sources(self.sources('2026-12-01', '2099-01-01'))

    def test_valid_and_rss_dates_are_accepted(self):
        rows = _blog_sources(self.sources('2026-12-01', 'Mon, 30 Nov 2026 10:00:00 GMT'))
        self.assertEqual(rows[0]['published_at'], '2026-12-01')
        self.assertEqual(rows[1]['published_at'], 'Mon, 30 Nov 2026 10:00:00 GMT')

    def test_unrecognized_spelling_is_kept_not_invented(self):
        rows = _blog_sources(self.sources('2026. 12. 1', '2026-11-20'))
        self.assertEqual(rows[0]['published_at'], '2026. 12. 1')


if __name__ == '__main__':
    unittest.main()
