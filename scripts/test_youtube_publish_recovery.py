"""Exercise credential failure and explicit retry through real SQLite ledgers."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from contextlib import closing
from unittest.mock import Mock, patch

from scripts.test_pipeline_youtube_native import YouTubeNativeTests
from features.drama_synthesis.youtube import YouTubeHTTPError
from features.pipeline_dispatch.adapters import LedgerAdapter, LedgerSpec, AdapterRegistry, AdapterError
from features.pipeline_dispatch.core import DispatchStore
from features.youtube_auto_publish.templates import WorkflowError


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.f = YouTubeNativeTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.addCleanup(self.f.tearDown)

    def test_refresh_exhaustion_records_no_upload_intent_and_safe_failure(self):
        f = self.f
        f.bridge.client.refresh_access_token = Mock(side_effect=YouTubeHTTPError('youtube_token_refresh_unavailable', 'temporary', retryable=True))
        with patch('features.pipeline_dispatch.youtube_native.time.sleep'):
            with self.assertRaises(YouTubeHTTPError):
                f.prepare_upload()
        self.assertEqual(f.bridge.client.refresh_access_token.call_count, 2)
        self.assertEqual(f.store.youtube_task(f.task['id'])['video_attempt_count'], 0)
        result = f.bridge.fail(f.job, f.claim, {'error_code':'youtube_token_refresh_unavailable','unknown_outcome':False})
        self.assertTrue(result['canonical_no_write'])
        task = f.store.youtube_task(f.task['id'])
        self.assertEqual((task['status'], task['unknown_outcome'], task['video_attempt_count']), ('failed',0,0))
        with f.workflow.db() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM pipeline_youtube_operation').fetchone()[0],0)

    def test_identity_retry_then_success_grants_exactly_one_upload_intent(self):
        f = self.f
        f.bridge.client.verify_channel_identity = Mock(side_effect=[YouTubeHTTPError('youtube_channel_identity_unavailable','temporary'), None])
        with patch('features.pipeline_dispatch.youtube_native.time.sleep'):
            f.prepare_upload()
        self.assertEqual(f.bridge.client.verify_channel_identity.call_count, 2)
        self.assertEqual(f.store.youtube_task(f.task['id'])['video_attempt_count'],1)
        result = f.bridge.fail(f.job, f.claim, {'error_code':'crash_after_grant','unknown_outcome':True})
        self.assertFalse(result['canonical_no_write'])
        self.assertEqual(f.store.youtube_task(f.task['id'])['status'],'unknown')

    def test_revoked_authorization_never_retried(self):
        f = self.f
        f.bridge.client.refresh_access_token = Mock(side_effect=YouTubeHTTPError('youtube_token_refresh_failed','expired'))
        with self.assertRaises(YouTubeHTTPError): f.prepare_upload()
        self.assertEqual(f.bridge.client.refresh_access_token.call_count,1)
        self.assertEqual(f.store.youtube_task(f.task['id'])['video_attempt_count'],0)

    def test_credential_replica_failure_retries_reads_without_duplicating_intent(self):
        f=self.f
        original=f.workflow.channel_directory.repository.credential()
        f.workflow.channel_directory.repository.credential=Mock(side_effect=[WorkflowError('material_query_failed','temporary'),original])
        with patch('features.pipeline_dispatch.youtube_native.time.sleep'):f.prepare_upload()
        self.assertEqual(f.workflow.channel_directory.repository.credential.call_count,2)
        self.assertEqual(f.store.youtube_task(f.task['id'])['video_attempt_count'],1)

    def test_exhausted_credential_lookup_has_specific_code_and_no_intent(self):
        f=self.f
        f.workflow.channel_directory.repository.credential=Mock(side_effect=WorkflowError('material_query_busy','temporary'))
        with patch('features.pipeline_dispatch.youtube_native.time.sleep'):
            with self.assertRaisesRegex(AdapterError,'youtube_credential_lookup_unavailable'):f.prepare_upload()
        self.assertEqual(f.store.youtube_task(f.task['id'])['video_attempt_count'],0)
        with f.workflow.db() as c:self.assertEqual(c.execute('SELECT count(*) FROM pipeline_youtube_operation').fetchone()[0],0)

    def test_queued_display_is_waiting_and_failure_remains_visible(self):
        f=self.f
        body={'id':'prep1','status':'uploading','phase':'upload','publish_id':f.task['id'],
              'creator':{'tenant_key':'t','user_id':'user1'},'channel':{'name':'channel'},
              'material':{'name':'video'},'versions':[],'current_version':1,'publish_at':''}
        with f.workflow.db(True) as c:
            c.execute("UPDATE drama_youtube_publish SET status='queued' WHERE id=?",(f.task['id'],))
        self.assertEqual(f.workflow._dto(body,body['creator'],summary=True)['status'],'queued')
        with f.workflow.db(True) as c:
            c.execute("UPDATE drama_youtube_publish SET status='failed',error_code='pipeline_lease_lost' WHERE id=?",(f.task['id'],))
        self.assertEqual(f.workflow._dto(body,body['creator'],summary=True)['status'],'publish_failed')

    def test_operator_retry_rearms_only_same_unstarted_task_once(self):
        f = self.f
        adapter = LedgerAdapter(LedgerSpec('youtube','publish',str(f.store.db_path),'drama_youtube_publish',module='youtube_auto_publish'),f.bridge)
        with tempfile.TemporaryDirectory() as root:
            dispatch = DispatchStore(Path(root)/'dispatch.db')
            # Current production shape: central failure, canonical failure,
            # an acknowledged old claim, and no platform write permit.
            f.bridge.fail(f.job,f.claim,{'error_code':'pipeline_lease_lost','unknown_outcome':False})
            offer = adapter.project(adapter.read(f.task['id']))
            central = dispatch.offer(offer)
            with dispatch.transaction() as c:
                c.execute("UPDATE pipeline_job SET status='failed',generation=1 WHERE id=?",(central['id'],))
            dispatch.offer(offer)
            self.assertEqual(dispatch.get_job(central['id'])['status'],'failed')
            f.store.retry_reviewed_youtube(f.task['id'])
            retry = adapter.project(adapter.read(f.task['id']))
            self.assertTrue(retry['source_revision'].isdigit())
            restored = dispatch.offer(retry)
            self.assertEqual((restored['id'],restored['status'],restored['generation']), (central['id'],'queued',1))
            dispatch.offer(retry)
            with closing(dispatch.connect()) as c:
                self.assertEqual(c.execute("SELECT count(*) FROM pipeline_event WHERE event_type='youtube_publish_retry_requested'").fetchone()[0],1)
            successor = dict(f.job,generation=2)
            descriptor = f.bridge.reserve(successor,{'claim_token':'new-claim-token-long-enough'})
            self.assertEqual(descriptor['request']['title'],f.task['title'])
            self.assertEqual(descriptor['artifact']['url'],f.task['source_url'])

    def test_retry_projection_cannot_release_unknown_or_written_task(self):
        f = self.f
        adapter = LedgerAdapter(LedgerSpec('youtube','publish',str(f.store.db_path),'drama_youtube_publish',module='youtube_auto_publish'),f.bridge)
        f.prepare_upload()
        f.bridge.fail(f.job,f.claim,{'error_code':'upload_uncertain','unknown_outcome':True})
        with self.assertRaises(Exception): f.store.retry_reviewed_youtube(f.task['id'])
        with tempfile.TemporaryDirectory() as root:
            dispatch=DispatchStore(Path(root)/'d.db')
            offer=adapter.project(adapter.read(f.task['id']))
            central=dispatch.offer(offer)
            with dispatch.transaction() as c:
                c.execute("UPDATE pipeline_job SET status='unknown',generation=1 WHERE id=?",(central['id'],))
            dispatch.offer(dict(offer,source_revision='999'))
            self.assertEqual(dispatch.get_job(central['id'])['status'],'unknown')

    def appointment_race(self):
        f = self.f
        adapter = LedgerAdapter(LedgerSpec('youtube','publish',str(f.store.db_path),'drama_youtube_publish'), f.bridge)
        due = '2099-11-04T00:00:00Z'
        key = f.job['source_key']
        video = 'known_video'
        pending = dict(adapter.read(f.task['id']), status='submitted', video_state='submitted',
                       video_attempt_count=1, publish_at=due, video_id=video, pipeline_dispatch_key=key,
                       updated_at_utc='2026-12-23T04:09:29Z')
        scheduled = dict(pending, status='scheduled', schedule_status='armed', schedule_command_status='confirmed',
                         schedule_confirmed_publish_at=due, lease_owner='', updated_at_utc='2026-12-23T04:09:33Z')
        snapshot = adapter.project(pending)
        self.assertEqual(snapshot['status'], 'unknown')
        store = DispatchStore(Path(self.f.temp.name)/'race.db')
        job = store.offer(dict(snapshot,status='ready',legacy_inflight=False,unknown_outcome=False))
        proof = dict(source_key=key, status='scheduled', publish_id=video)
        continuation = dict(video_id=video, scheduled_at=due)
        with store.transaction() as c:
            c.execute("UPDATE pipeline_job SET status='ready',generation=1,source_status='scheduled',"
                      "payload_json=?,scheduled_at=?,canonical_receipt=? WHERE id=?",
                      (json.dumps({'continuation':continuation}),due,json.dumps(proof),job['id']))
            c.execute("INSERT INTO pipeline_checkpoint VALUES('visibility',?,1,'youtube_visibility','digest',?)",
                      (job['id'],'2026-12-23T04:09:33.971+00:00'))
            c.execute('DELETE FROM pipeline_legacy_resource WHERE job_id=?',(job['id'],))
        return store,job['id'],adapter,pending,scheduled,snapshot,proof,continuation

    def test_active_upload_is_not_its_own_legacy_publisher(self):
        store, identity, adapter, pending, scheduled, snapshot, proof, continuation = self.appointment_race()
        resource = 'youtube:task:' + str(pending['id'])
        with store.transaction() as c:
            c.execute("UPDATE pipeline_job SET status='running',external_intent=1 WHERE id=?", (identity,))
            c.execute("INSERT INTO pipeline_resource VALUES(?,?,1,0,0)", (resource,identity))
        for state in ('submitted','processing'):
            store.offer(adapter.project(dict(pending,status=state)))
        with store.transaction() as c:
            self.assertEqual(tuple(c.execute('SELECT generation,quarantined,legacy FROM pipeline_resource WHERE job_id=?',(identity,)).fetchone()),(1,0,0))
            self.assertFalse(c.execute('SELECT 1 FROM pipeline_legacy_resource WHERE job_id=?',(identity,)).fetchone())
            c.execute("DELETE FROM pipeline_resource WHERE job_id=?",(identity,))
            c.execute("UPDATE pipeline_job SET status='ready',external_intent=0 WHERE id=?", (identity,))
        store.offer(adapter.project(scheduled))
        with closing(store.connect()) as c:
            self.assertFalse(c.execute('SELECT 1 FROM pipeline_legacy_resource WHERE job_id=?',(identity,)).fetchone())

    def test_explicit_unknown_and_existing_legacy_fence_are_preserved(self):
        store, identity, adapter, pending, _, snapshot, *_ = self.appointment_race()
        resource = 'youtube:task:' + str(pending['id'])
        with store.transaction() as c:
            c.execute("UPDATE pipeline_job SET status='running' WHERE id=?", (identity,))
            c.execute("INSERT INTO pipeline_resource VALUES(?,?,1,0,0)",(resource,identity))
        store.offer(adapter.project(dict(pending,unknown_outcome=1)))
        store.offer(snapshot)
        with closing(store.connect()) as c:
            self.assertTrue(c.execute('SELECT 1 FROM pipeline_legacy_resource WHERE resource_key=? AND job_id=?',(resource,identity)).fetchone())

    def test_submitted_snapshot_after_confirmation_is_ignored(self):
        store, identity, adapter, pending, scheduled, snapshot, *_ = self.appointment_race()
        for old in (snapshot, adapter.project(dict(pending,status='processing'))):
            saved = store.offer(old)
            self.assertEqual((saved['status'],saved['source_status'],saved['generation']),('ready','scheduled',1))
        with closing(store.connect()) as c:
            self.assertFalse(c.execute('SELECT 1 FROM pipeline_legacy_resource WHERE job_id=?',(identity,)).fetchone())
            self.assertFalse(c.execute('SELECT 1 FROM pipeline_operation WHERE job_id=?',(identity,)).fetchone())
        for change in (dict(video_id='other_video'),dict(publish_at='2099-11-05T00:00:00Z'),
                       dict(unknown_outcome=1), dict(updated_at_utc='2026-12-23T04:09:35Z'),
                       dict(updated_at_utc='2026-12-23T04:09:33Z'),dict(pipeline_dispatch_key=''),
                       dict(status='unknown'),dict(schedule_operation_id='pending-control')):
            with self.subTest(change=change):
                with store.transaction() as c:
                    c.execute("UPDATE pipeline_job SET status='ready' WHERE id=?",(identity,))
                self.assertEqual(store.offer(adapter.project(dict(pending,**change)))['status'],'unknown')
        with store.transaction() as c:
            c.execute("UPDATE pipeline_job SET status='ready',generation=2 WHERE id=?",(identity,))
        self.assertEqual(store.offer(snapshot)['status'],'unknown')

    def test_recovered_appointment_only_repairs_its_error_label(self):
        store, identity, adapter, _, scheduled, _, proof, continuation = self.appointment_race()
        offer = adapter.project(scheduled)
        with store.transaction() as c:
            c.execute("UPDATE pipeline_job SET error_code='canonical_unknown_outcome' WHERE id=?",(identity,))
        before = store.get_job(identity)
        for _ in range(2):
            saved = store.offer(offer)
            self.assertEqual(saved['error_code'],'')
            for k in ('id','generation','payload','scheduled_at','status','canonical_receipt','external_intent'):
                self.assertEqual(saved[k],before[k])
        with store.transaction() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM pipeline_event WHERE job_id=? AND event_type='youtube_schedule_error_cleared'", (identity,)).fetchone()[0],1)
            c.execute("UPDATE pipeline_job SET status='unknown',error_code='canonical_unknown_outcome' WHERE id=?",(identity,))
        self.assertEqual(store.offer(offer)['status'],'unknown')
        current = store.get_job(identity)
        verified = dict(dispatch_completed=True,canonical_receipt=proof,continuation=continuation)
        store.reconcile_native(identity, verified)
        store.rearm_native_schedule(current, verified)
        self.assertEqual(store.get_job(identity)['error_code'],'')
        with store.transaction() as c:
            c.execute("UPDATE pipeline_job SET error_code='other' WHERE id=?",(identity,))
        self.assertEqual(store.offer(offer)['error_code'],'other')

    def test_confirmed_appointment_stays_parked_but_actual_unknown_is_fenced(self):
        f=self.f
        adapter=LedgerAdapter(LedgerSpec('youtube','publish',str(f.store.db_path),'drama_youtube_publish',module='youtube_auto_publish'),f.bridge)
        due='2099-11-04T00:00:00Z'
        with f.workflow.db(True) as c:
            c.execute("UPDATE drama_youtube_publish SET status='scheduled',schedule_status='armed',publish_at=?,schedule_confirmed_publish_at=?,video_id='same_video1',video_attempt_count=1,lease_owner='',lease_expires_at_utc='' WHERE id=?",(due,due,f.task['id']))
        offer=adapter.project(adapter.read(f.task['id']))
        self.assertEqual(offer['status'],'unknown') # Attempt count alone is not a failed appointment.
        continuation={'video_id':'same_video1','scheduled_at':due}
        self.assertEqual(offer['confirmed_youtube_schedule'],continuation)
        with tempfile.TemporaryDirectory() as root:
            dispatch=DispatchStore(Path(root)/'d.db')
            job=dispatch.offer(offer)
            with dispatch.transaction() as c:
                c.execute("UPDATE pipeline_job SET status='ready',generation=1,payload_json=?,scheduled_at=? WHERE id=?",(json.dumps({'continuation':continuation}),due,job['id']))
                c.execute('DELETE FROM pipeline_legacy_resource WHERE job_id=?',(job['id'],))
            for _ in range(3):dispatch.offer(offer)
            saved=dispatch.get_job(job['id'])
            self.assertEqual((saved['status'],saved['generation'],saved['scheduled_at']),('ready',1,due))
            with closing(dispatch.connect()) as c:
                self.assertFalse(c.execute('SELECT 1 FROM pipeline_legacy_resource WHERE job_id=?',(job['id'],)).fetchone())
            with f.workflow.db(True) as c:c.execute("UPDATE drama_youtube_publish SET status='unknown',unknown_outcome=1 WHERE id=?",(f.task['id'],))
            dispatch.offer(adapter.project(adapter.read(f.task['id'])))
            self.assertEqual(dispatch.get_job(job['id'])['status'],'unknown')


if __name__ == '__main__': unittest.main()
