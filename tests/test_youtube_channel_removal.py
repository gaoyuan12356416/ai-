"""Only fixture channels and temporary SQLite ledgers. No OAuth, publishing or remote writes."""
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

import test_youtube_channel_pool as support
from features.youtube_auto_publish.channels import ChannelDirectory
from features.youtube_auto_publish.templates import WorkflowError


class ChannelRemoval(unittest.TestCase):
    def setUp(self):
        self.case = case = support.ChannelPools()
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.w, self.actor = case.w, case.actor
        self.ids = [r['channel_id'] for r in case.options]
        self.entries = [dict(id=r['id'], channel_id=r['channel_id'], version=0) for r in case.options]
        self.other = dict(self.actor, tenant_key='another')
        case.catalog.configuration = lambda: (None, dict(configured=True))

    def change(self, *entries, remove=True):
        return self.w.change_channel_list(self.actor, dict(channels=list(entries)), remove=remove)

    def global_change(self, action, **kwargs):
        version = self.w.global_pool.listing(self.actor, 'all', 1)['pool']['version']
        return self.w.global_pool.change(self.actor, action, dict(expected_version=version, **kwargs))

    def test_batch_directory_isolation_duplicates_and_stale_restore(self):
        self.case.options[0].update(eligible=False, auth_status='blocked')
        self.case.options[1].update(auth_status='checking')
        a, b = self.entries
        result = self.change(a, b, a)
        self.assertEqual(result['changed'], self.ids)
        self.assertFalse(self.w.channel_options(self.actor)['channels'])
        self.assertFalse(self.w.channel_list(self.case.other)['channels'])
        self.assertEqual(len(self.w.channel_list(self.other)['channels']), 2)
        deleted = self.w.channel_list(self.actor)['deleted_channels']
        self.assertEqual([r['removal_version'] for r in deleted], [1, 1])
        self.assertNotIn('youtube_account_id', deleted[0])
        self.assertNotIn('scopes', deleted[0])
        self.assertEqual(self.change(a,b)['skipped'], self.ids)
        self.change(dict(a,version=1), remove=False)
        self.assertEqual(self.change(a)['skipped'], self.ids[:1])
        self.assertEqual(self.w.channel_list(self.actor)['channels'][0]['removal_version'], 2)
        self.assertTrue(self.w.get_channel_template(self.actor,'1')['template']['cover_requirements_template'])

    def test_fresh_identity_no_tokens_and_mixed_stale_batch(self):
        repo = Mock(schema='example')
        repo.query_runner.return_value=[('1', self.ids[0]), ('2', 'changed')]
        self.w.channel_directory=ChannelDirectory(repo)
        result=self.change(*self.entries)
        self.assertEqual(result['changed'], self.ids[:1])
        self.assertEqual(result['skipped'], self.ids[1:])
        repo.query_runner.assert_called_once()
        sql=repo.query_runner.call_args.args[0]
        self.assertIn('1479',sql)
        self.assertNotIn('account_token',sql)
        self.assertNotIn('account_credentials',sql)
        for malformed in [[], [dict(self.entries[0],id='1) OR 1=1')], [dict(self.entries[0],version=True)], [None]]:
            with self.assertRaises(WorkflowError):
                self.change(*malformed)
        repo.query_runner.assert_called_once()

    def test_single_delete_fences_claims_and_stale_clients(self):
        self.case.add(['20','21'])
        self.case.enable()
        task = self.case.planner.claim(self.case.key)
        self.assertTrue(self.case.planner.prepare(self.case.key,task))
        frozen=self.case.tasks()
        claim = self.case.planner.claim(self.case.key)
        self.assertIsNotNone(claim)
        self.change(self.entries[0])
        self.assertFalse(self.case.planner.prepare(self.case.key,claim))
        self.assertEqual(self.case.tasks(),frozen)
        self.assertEqual(len(frozen),1)
        with self.w.db() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM youtube_channel_pool_slot').fetchone()[0],1)
        with self.assertRaises(WorkflowError):
            self.w.pools.change(self.actor,'1','enable',dict(channel_id=self.ids[0]))
        with self.assertRaises(WorkflowError):
            self.global_change('settings',channels=self.ids, mode='fixed',times=['08:30'])
        with self.assertRaises(WorkflowError):
            self.w.create_task(self.actor,dict(material_id='92',channel_id='1',title_template='A',
                description_template='B',cover_source='ai',requirements='Story',operation_id='manual-yt-123456789'))
        self.change(dict(self.entries[0],version=1),remove=False)
        pool=self.case.listing()['pool']
        self.assertFalse(pool['enabled'])
        self.assertEqual(pool['pending'],1)

    def test_only_targeted_global_claims_return_to_queue_and_last_removal_pauses(self):
        self.case.save_template('2')
        self.global_change('settings',channels=self.ids, mode='fixed',times=['12:00'])
        preview=self.global_change('items/preview',material_ids=['21','22'])
        self.global_change('items',preview_id=preview['preview_id'])
        self.global_change('enable')
        with self.w.db(True) as c:
            c.execute("INSERT INTO youtube_pool_profile_meta VALUES(1,'2026-10-10','2026-12-13','time','v')")
            for mid in ['21','22']:
                c.execute("INSERT INTO youtube_pool_classification VALUES(?,'en','{}',0)",('original-'+mid,))
        with patch.object(self.case.planner,'prepare',return_value=True) as reserve:
            self.case.planner.tick()
        claims={args[0][0][1]:args[0][1] for args in reserve.call_args_list}
        self.assertEqual(set(claims),set(self.ids))
        result=self.change(self.entries[0])
        self.assertEqual(result['pool']['channels'],self.ids[1:])
        self.assertTrue(result['pool']['enabled'])
        for i,ch in enumerate(self.ids):
            self.assertEqual(self.case.planner.prepare(('t',ch),claims[ch]),i==1)
        self.assertEqual(self.case.tasks()[0]['channel']['channel_id'],self.ids[1])
        self.assertEqual(self.w.global_pool.listing(self.actor,'pending',1)['counts']['pending'],1)
        self.assertFalse(self.change(self.entries[1])['pool']['enabled'])
        self.assertEqual(len(self.case.tasks()),1)

    def test_concurrent_delete_and_rollback(self):
        with patch('features.youtube_auto_publish.channel_pool.release_claims',side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.change(*self.entries)
        self.assertFalse(self.w.channel_list(self.actor)['deleted_channels'])
        with ThreadPoolExecutor(max_workers=2) as workers:
            results=list(workers.map(lambda _:self.change(*self.entries),range(2)))
        self.assertEqual(sorted(len(r['changed']) for r in results),[0,2])
