import unittest

from nexus import qa


def item(key, score, maximum=10, stage='plan', fix=None):
    return {'key': key, 'label': key, 'max': maximum, 'score': score,
            'stage': stage, 'fix': fix}


class ScoreTests(unittest.TestCase):
    def test_unmeasured_items_are_excluded_not_counted_as_zero(self):
        result = qa.score([item('a', 10), item('b', None, 10)])
        self.assertEqual((result['earned'], result['available']), (10, 10))
        self.assertEqual(result['score_percent'], 100.0)
        self.assertTrue(result['passed'])

    def test_a_weak_item_fails_even_above_the_percent_line(self):
        result = qa.score([item('a', 100, 100), item('b', 4, 10)])
        self.assertEqual(result['score_percent'], 94.5)
        self.assertFalse(result['passed'])
        self.assertEqual(result['weak_items'], ['b'])
        self.assertEqual(result['failed_stage'], 'plan')

    def test_percent_below_the_line_fails_at_the_weakest_stage(self):
        result = qa.score([item('a', 5, 10, 'script'), item('b', 3, 10, 'plan')])
        self.assertEqual(result['score_percent'], 40.0)
        self.assertFalse(result['passed'])
        # Only b falls under the 50% item floor, so its stage names the failure.
        self.assertEqual(result['failed_stage'], 'plan')

    def test_fix_requests_only_cover_lost_points(self):
        result = qa.score([item('a', 10), item('b', 6, fix='사례를 넣으세요')])
        self.assertEqual(result['fix_requests'], ['b: 사례를 넣으세요'])

    def test_no_measured_items_cannot_pass(self):
        result = qa.score([item('a', None), item('b', None)])
        self.assertEqual(result['available'], 0)
        self.assertEqual(result['score_percent'], 0.0)
        self.assertFalse(result['passed'])

    def test_record_keeps_the_independent_reviewer_identity(self):
        row = qa.record('youtube_content', task_id='t1', agent='T4-3', team='T4',
                        items=[item('a', 10)], verdict={'strengths': []})
        self.assertEqual(row['schema'], 1)
        self.assertEqual(row['status'], 'QA_PASSED')
        self.assertEqual(row['agent'], 'T4-3')
        self.assertNotIn('producer_model', row)


if __name__ == '__main__':
    unittest.main()
