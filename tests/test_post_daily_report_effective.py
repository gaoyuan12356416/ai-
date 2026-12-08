import unittest
from features.post_daily_report.effective import apply
from features.post_daily_report.report import total, validate_channel
from features.post_daily_report.accounting import effective_state
from tests import test_post_daily_report_fb as fb_fixture
from tests import test_post_daily_report_x as x_fixture


class EffectiveTests(unittest.TestCase):
    def test_excludes_skips_once_preserves_plan_and_uncertainty(self):
        channel = {'channel': 'FB', 'accounting': 'actual-fb-v2', 'rows': [dict(expected=10, published=3, late=1,
            failed=1, unknown=1, pending=1, policy_skipped=3)]}
        apply(channel); apply(channel); validate_channel(channel)
        self.assertEqual(channel['rows'][0]['expected'], 7)
        self.assertEqual(channel['rows'][0]['planned_expected'], 10)
        self.assertEqual(total(channel['rows'])['missing'], 3)
        lower = apply({'rows': [dict(expected=None, known_expected=10, policy_skipped=3, published=4)]})
        self.assertIsNone(total(lower['rows'])['expected'])
        self.assertEqual(total(lower['rows'])['expected_lower_bound'], 7)

    def test_selection_wait_does_not_hide_real_unknown_resource(self):
        job = dict(id=1, channel='x', family='auto', stage='prepare', status='queued', source_status='pending',
                   hold_reason='adapter_unavailable', error_code='', scheduled_at='2026-12-07T00:00:00Z', resource_keys_json='["account:1"]')
        ctx = {'jobs': {'x:auto:1': [job]}, 'blocked_resources': set()}
        self.assertEqual(effective_state(ctx, 'x:auto:1')['code'], 'selection_pending')
        ctx['blocked_resources'].add('account:1')
        self.assertEqual(effective_state(ctx, 'x:auto:1')['code'], 'blocked_by_unknown')


class FBSkipTests(unittest.TestCase):
    setUp = fb_fixture.FBReportTests.setUp
    run_row = fb_fixture.FBReportTests.run_row
    task = fb_fixture.FBReportTests.task
    row = fb_fixture.FBReportTests.row
    result = fb_fixture.FBReportTests.result

    def test_only_proven_preselection_skips_are_excluded(self):
        self.run_row(pages=3)
        self.db.execute('CREATE TABLE fb_auto_publish_attempt(task_id INTEGER,error_code TEXT)')
        self.db.execute('ALTER TABLE fb_auto_task ADD COLUMN material_id TEXT')
        for i in (1, 2, 3):
            self.task(task_id=i, status='skipped', ledger_status=None)
        self.db.execute("UPDATE fb_auto_task SET graph_post_id='',skip_reason='fb_auto_batch_materials_exhausted'")
        self.db.execute("INSERT INTO fb_auto_publish_attempt VALUES(2,'fb_graph_190')")
        self.db.execute("UPDATE fb_auto_task SET material_id='chosen' WHERE id=3")
        row = self.row()
        self.assertEqual((row['planned_expected'], row['expected'], row['policy_skipped']), (3, 2, 1))


class XSkipTests(unittest.TestCase):
    setUp = x_fixture.XCollectorTests.setUp
    insert = x_fixture.XCollectorTests.insert
    plan = x_fixture.XCollectorTests.plan
    template = x_fixture.XCollectorTests.template
    result = x_fixture.XCollectorTests.result

    def test_account_precheck_excludes_only_zero_attempt_before_cutoff(self):
        self.template(accounts=[1, 2, 3, 4])
        for field, kind in [('publish_attempt_count', 'INTEGER'), ('execution_run_id', 'INTEGER'), ('execution_log_id', 'INTEGER'), ('finished_at_utc', 'TEXT')]:
            self.auto.execute('ALTER TABLE x_auto_task ADD COLUMN ' + field + ' ' + kind)
        self.insert(self.auto, 'x_auto_run', id=1, template_id=1, template_version=1, trigger_type='auto', shanghai_date=self.window.date, publish_time='09:00', status='completed')
        for i in (1, 2, 3, 4):
            self.insert(self.auto, 'x_auto_task', id=i, run_id=1, account_id=str(i), status='failed', error_code='x_account_not_publishable',
                        publish_attempt_count=1 if i == 2 else 0, unknown_outcome=1 if i == 3 else 0,
                        finished_at_utc='2026-09-09T00:00:00Z' if i == 4 else '2026-09-07T01:00:00Z')
        _, rows = self.result()
        row = rows['auto_template']
        self.assertEqual((row['planned_expected'], row['expected'], row['policy_skipped']), (4, 3, 1))
        self.assertEqual((row['failed'], row['unknown'], row['pending']), (1, 1, 1))

    def test_selection_skip_after_cutoff_keeps_original_effective_demand(self):
        self.template(accounts=[1])
        self.auto.execute('ALTER TABLE x_auto_task ADD COLUMN finished_at_utc TEXT')
        self.insert(self.auto, 'x_auto_run', id=1, template_id=1, template_version=1, trigger_type='auto', shanghai_date=self.window.date, publish_time='09:00', status='completed')
        self.insert(self.auto, 'x_auto_task', id=1, run_id=1, account_id='1', status='no_candidate', error_code='x_auto_no_eligible_material', finished_at_utc='2026-09-09T00:00:00Z')
        _, rows = self.result()
        self.assertEqual((rows['auto_template']['expected'], rows['auto_template']['policy_skipped'], rows['auto_template']['pending']), (1, 0, 1))
