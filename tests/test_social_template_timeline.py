import unittest
from features.social_analytics.template_timeline import enrich, intervals, timestamp
from tests.test_social_analytics import ACTOR, catalog, params, summarize


class TemplateTimelineTests(unittest.TestCase):
    def test_receipts_deduplicate_and_keep_days_when_template_is_only_group(self):
        facts = [dict(id='p1', date='2026-10-18', kind='post'), dict(id='p2', date='2026-10-19', kind='post')]
        first = catalog('x', publish_template='x:1', publications=facts)
        result = summarize([first, dict(first, link_id='duplicate')], [], group_by=['publish_template'],
                           start=['2026-10-18'], end=['2026-10-19'], platform=['x'])
        self.assertEqual(result['template_timeline']['rows'][0]['counts'], [1, 1])
        self.assertEqual(result['totals']['published_count'], 2)

    def test_shared_template_and_actor_scope_follow_report_resolution(self):
        first = catalog('x', publish_template='x:1', publications=[dict(id='p1', date='2026-10-19', kind='post')])
        second = dict(first, publish_template='x:2', link_id='duplicate')
        invisible = catalog('x', campaign='private', tenant='another', publish_template='x:99',
                            publications=[dict(id='p99', date='2026-10-19', kind='post')])
        result = summarize([first, second, invisible], [], actor=ACTOR, group_by=['publish_template'], platform=['x'])
        rows = result['template_timeline']['rows']
        self.assertEqual(sum(sum(row['counts']) for row in rows), 1)
        self.assertEqual(next(row for row in rows if row['template'] == 'shared')['counts'], [1])
        self.assertNotIn('x:99', [row['template'] for row in rows])

    def test_midday_toggles_and_update_close_interval_at_exact_utc_time(self):
        states = intervals('2026-10-17', [
            ('2026-10-17', 1, 'disabled'), ('2026-10-18T12:00:00Z', 2, 'enabled'),
            ('2026-10-19T06:00:00Z', 3, 'disabled'), ('2026-10-19T09:00:00Z', 4, 'enabled'),
        ], 'enabled', '2026-10-19T09:00:00Z', '2026-10-19T09:00:00Z',
            timestamp('2026-10-18'), timestamp('2026-10-20'), timestamp('2026-10-20'))
        self.assertEqual([s['state'] for s in states], ['disabled', 'enabled', 'disabled', 'enabled'])
        hours = sum((timestamp(s['end']) - timestamp(s['start'])).total_seconds()/3600 for s in states if s['state'] == 'enabled')
        self.assertEqual(hours, 33)

    def test_missing_history_never_backfills_current_switch_over_past_days(self):
        states = intervals('2026-10-01', [], 'enabled', '2026-10-19T12:00:00Z', '',
                           timestamp('2026-10-18'), timestamp('2026-10-20'), timestamp('2026-10-19T16:00:00Z'))
        self.assertEqual([s['state'] for s in states], ['unknown', 'enabled', 'future'])
        self.assertEqual(states[0]['end'], '2026-10-19T12:00:00+00:00')

    def test_out_of_band_state_change_does_not_extend_obsolete_event(self):
        states = intervals('2026-10-01', [('2026-10-10', 1, 'enabled')], 'disabled', '2026-10-19', '',
                           timestamp('2026-10-18'), timestamp('2026-10-20'), timestamp('2026-10-20'))
        self.assertEqual([s['state'] for s in states], ['unknown', 'disabled'])

    def test_zero_templates_respect_tenant_owner_filters_and_missing_dates(self):
        def template(key, tenant='t', owner='alice'):
            return dict(template=key, platform='x', label=key, tenant=tenant, owner=owner, current_state='enabled',
                        created='2026-10-01', updated='2026-10-18', enabled_at='2026-10-18')
        source = {key: template(key, tenant, owner) for key, tenant, owner in [('x:1','t','alice'), ('x:2','t','bob'), ('x:3','other','alice')]}
        query = params(group_by=['publish_template'], platform=['x'], start=['2026-10-18'], end=['2026-10-19'])
        report = summarize([], [], actor=ACTOR, group_by=['publish_template'], platform=['x'], start=['2026-10-18'])
        report['meta'].update(range_start='2026-10-19', range_end='2026-10-19')
        enrich(report, dict(ACTOR, role='user', user_id='alice'), query, {}, source_data=(source, {}, []), now=timestamp('2026-10-20'))
        rows = report['template_timeline']['rows']
        self.assertEqual([row['template'] for row in rows], ['x:1'])
        self.assertEqual(rows[0]['counts'], [None, 0])
        self.assertEqual(rows[0]['enabled_hours'], 48)
        query['filters']['drama'] = {'42'}
        report['template_timeline']['rows'] = []
        enrich(report, ACTOR, query, {}, source_data=(source, {}, []), now=timestamp('2026-10-20'))
        self.assertEqual(report['template_timeline']['rows'], [])

    def test_non_template_query_has_no_timeline_or_history_io(self):
        result = summarize([catalog()], [], group_by=['platform'])
        self.assertNotIn('template_timeline', result)
        enrich(result, ACTOR, params(), {})


if __name__ == '__main__':
    unittest.main()
