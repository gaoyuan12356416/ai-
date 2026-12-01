import unittest
from features.social_analytics.template_timeline import enrich, intervals, timestamp
from tests.test_social_analytics import ACTOR, catalog, metric, params, summarize


class TemplateTimelineTests(unittest.TestCase):
    def test_income_and_weighted_per_post_follow_scoped_report_not_daily_average(self):
        dates = ['2026-10-17', '2026-10-18', '2026-10-19']
        facts = [dict(id=str(i), date=dates[0] if i < 2 else dates[2], kind='post') for i in range(5)]
        first = catalog('x', publish_template='x:1', publications=facts)
        values = [metric('x', cents=cents, date=day) for day, cents in zip(dates, [1001, 333, 1999])]
        private = catalog('x', campaign='private', tenant='another', publish_template='x:99')
        for groups in ['publish_template', 'date,publish_template,owner']:
            result = summarize([first, dict(first, link_id='duplicate'), private],
                               values + [metric('x', campaign='private', cents=999999)], actor=ACTOR,
                               start=[dates[0]], group_by=[groups], platform=['x'], page_size=['20'])
            row = result['template_timeline']['rows'][0]
            self.assertEqual(len(result['template_timeline']['rows']), 1)
            self.assertEqual(row['counts'], [2, 0, 3])
            self.assertEqual([v['revenue_cents'] for v in row['daily_metrics']], [1001, 333, 1999])
            self.assertEqual([v['revenue_per_publish'] for v in row['daily_metrics']], [5.005, None, 6.6633])
            self.assertEqual(row['period_metrics']['revenue'], 33.33)
            self.assertEqual(row['period_metrics']['revenue_per_publish'], 6.666)
            for key in ('revenue_cents', 'revenue', 'revenue_per_publish'):
                self.assertEqual(row['period_metrics'][key], result['totals'][key])

    def test_missing_income_is_not_zero_and_known_zero_is_zero(self):
        first = catalog('x', publish_template='x:1', publications=[dict(id='p1', date='2026-10-17', kind='post')])
        result = summarize([first], [metric('x', cents=0)], platform=['x'], start=['2026-10-17'], group_by=['publish_template'])
        row = result['template_timeline']['rows'][0]
        self.assertEqual([v['revenue'] for v in row['daily_metrics']], [None, None, 0])
        self.assertEqual([v['revenue_per_publish'] for v in row['daily_metrics']], [None, None, None])
        self.assertEqual(row['period_metrics']['data_status'], 'partial')

    def test_income_pending_and_outside_warehouse_coverage_are_visible(self):
        query = params(start=['2026-10-18'], group_by=['publish_template'], platform=['x'])
        result = summarize([catalog('x', publish_template='x:1')], [metric('x', cents=123)],
                           start=['2026-10-18'], group_by=['publish_template'], platform=['x'])
        source = result['template_timeline']['rows'][0]['sources'][0]
        result['meta'].update(range_start='2026-10-19', range_end='2026-10-19', iaa_missing_dates={source:['2026-10-19']})
        enrich(result, ACTOR, query, {}, source_data=({}, {}, []), now=timestamp('2026-10-20'))
        row = result['template_timeline']['rows'][0]
        self.assertEqual(row['daily_metrics'][0]['data_status'], 'unavailable')
        self.assertIsNone(row['daily_metrics'][0]['revenue'])
        self.assertEqual(row['daily_metrics'][1]['revenue'], 1.23)
        self.assertTrue(row['daily_metrics'][1]['iaa_pending'])
        self.assertEqual(row['daily_metrics'][1]['data_status'], 'partial')
        self.assertTrue(row['period_metrics']['iaa_pending'])
        self.assertIsNone(row['period_metrics']['revenue_per_publish'])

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
        self.assertEqual([v['revenue'] for v in rows[0]['daily_metrics']], [None, None])
        self.assertIsNone(rows[0]['period_metrics']['revenue_per_publish'])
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
