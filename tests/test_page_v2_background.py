import copy
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
import importlib.util
from unittest.mock import patch

from features.fb_page_assignment_v2.selection import Selector, decide, eligible_pages
from features.fb_page_assignment_v2.snapshot import Catalog, compact, expand, read_bundle, canon
from features.fb_page_assignment_v2.ledger import Store
from tests.test_page_v2_catalog import data, make_snapshot


class BackgroundCatalogTests(unittest.TestCase):
    def test_alert_switch_probes_running_directory_and_closes_health_connection(self):
        helper = Path(__file__).resolve().parents[1] / "ops/fb-page-v2/switch_alert_receipts.py"
        spec = importlib.util.spec_from_file_location("switch_alert_receipts", helper)
        switch = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(switch)
        directory = Path("candidate").resolve()
        with patch.object(switch, "working_directory", return_value=directory), \
                patch.object(switch, "system", return_value="123"), \
                patch.object(switch.http.client, "HTTPConnection") as connect, \
                patch.object(switch.Path, "resolve", return_value=directory):
            response = connect.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"ok":true}'
            switch.activate(directory)
            connect.return_value.request.assert_called_once_with("GET", "/healthz")
            connect.return_value.close.assert_called_once()

    def test_original_queue_followup_is_delayed_and_receipts_frozen(self):
        from features.fb_page_assignment_v2.alerts import AlertHub, text_for
        clock = [10000]
        original = dict(id="timeout-" + "a"*32, kind="timeout", action="fault", detail="response_deadline",
                        external_task_id="3446196", page_group_id=24, at=clock[0])
        recovered = dict(original, id="recovered-1", action="recovered", external_task_id="3446197",
                         receipt_task_id="v2_" + "b"*32)
        with tempfile.TemporaryDirectory() as directory:
            hub = AlertHub(directory, clock=lambda: clock[0])
            hub.accept({"events": [original, recovered]})
            for _ in range(2):
                msg = hub.claim()
                self.assertNotEqual(msg["payload"]["mode"], "publication")
                hub.finish(msg, "sent")
            self.assertIsNone(hub.claim())
            clock[0] += 600
            msg = hub.claim()
            self.assertEqual(msg["payload"]["mode"], "publication")
            result = {"available": True, "rows": [{"parent":3446196, "pool":24, "queues":24,
                                                   "confirmed_queues":24, "ads":84}]}
            with patch("features.fb_page_assignment_v2.publication_receipts.snapshot", return_value=result) as lookup:
                hub.prepare_publication(msg)
                self.assertIn("84 个不同广告 ID", text_for(msg["payload"]))
                hub.finish(msg, "pending")
                clock[0] += 10
                retried = hub.claim()
                hub.prepare_publication(retried)
                self.assertEqual(msg["payload"], retried["payload"])
                self.assertEqual(lookup.call_count, 1)

    def test_reader_keeps_its_generation_and_new_cold_cache_starts_empty(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_snapshot(root, data())
            selector = Selector(Catalog(root), connection=lambda **_: None)
            selector._refresh()
            saved = selector._snapshot
            saved[1].cold["979", "title"] = {"de": ["revenge"]}
            with selector._selecting:
                updated = data()
                updated["version"] = "20261202T000000000000Z"
                make_snapshot(root, updated)
                self.assertTrue(selector._refresh())
                self.assertIs(selector._retired[0], saved)
                self.assertEqual(saved[1].cold["979", "title"]["de"], ["revenge"])
                self.assertFalse(selector._snapshot[1].cold)
            selector._refresh()
            self.assertFalse(selector._retired)

    def test_compact_roundtrip_preserves_every_exact_direction_and_page_decision(self):
        value=data()
        value['directions']['1479']['a']=['female',['en']]
        value['directions']['979']={'A':['male',['fr','en']]}
        packed=compact(value);restored=expand(packed)
        for app,rows in value['directions'].items():
            self.assertEqual(set(rows),set(restored['directions'][app]))
            for cid,(aud,langs) in rows.items():
                got=restored['directions'][app][cid]
                self.assertEqual((aud,set(langs)),(got[0],set(got[1])))
        self.assertIs(restored['directions']['1479']['A'],restored['directions']['1479']['a'])
        from features.fb_page_assignment.selector import _profile
        raw=[['2','en',0,0,1,0,1,''],['3','en',0,0,1,1,1,'']]
        drama={'A':dict(audience='female',language='en',themes=['revenge'])}
        choose=lambda d:decide(['A','A'],drama,eligible_pages(raw,{p:_profile(v) for p,v in d['pages'].items()}))
        self.assertEqual(choose(value),choose(restored))
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);head=make_snapshot(root,packed)
            self.assertEqual(read_bundle(root,head)[0],restored)

    def test_refresh_does_not_hold_request_and_corruption_keeps_verified_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);first=make_snapshot(root,data())
            source=Catalog(root);selector=Selector(source,connection=lambda **_:None)
            entered,release=threading.Event(),threading.Event()
            original=source.current
            def blocked():
                entered.set();release.wait(5);return original()
            selector.start_refresh(interval=.01)
            try:
                with patch.object(source,'current',blocked):
                    self.assertTrue(entered.wait(1))
                    started=time.monotonic()
                    self.assertEqual(selector.preload()[0],first)
                    self.assertLess(time.monotonic()-started,.05)
                    value=data();value['version']='20261201T010101000000Z'
                    second=make_snapshot(root,value)
                    # Readers still see the complete old generation while warming.
                    self.assertEqual(selector.preload()[0],first)
                    release.set()
                    until=time.monotonic()+1
                    while selector.preload()[0]!=second and time.monotonic()<until:time.sleep(.005)
                    self.assertEqual(selector.preload()[0],second)
                (root/'current.json').write_text('{broken')
                time.sleep(.04)
                self.assertEqual(selector.preload()[0],second)
            finally:
                release.set();selector.stop_refresh()

    def test_late_duplicate_timeout_never_reopens_recovered_signal(self):
        with tempfile.TemporaryDirectory() as directory:
            store=Store(directory)
            store.incident('timeout','external',24,'request_deadline',event_id='timeout-request')
            store.recovery('timeout')
            store.incident('timeout','external',24,'request_deadline',event_id='timeout-request')
            self.assertNotIn('timeout',store.active_incidents())
            with store.db() as db:
                rows=[json.loads(r[0]) for r in db.execute('SELECT body FROM alert_outbox')]
            self.assertEqual([r['action'] for r in rows].count('fault'),1)

    def test_recovery_message_distinguishes_new_health_from_old_task_outcome(self):
        from features.fb_page_assignment_v2.alerts import text_for
        message=text_for(dict(at=10000,started=9800,last_seen=9900,kind='timeout',
             reason='request_deadline',mode='recovered',affected=1,examples=[]))
        self.assertIn('后续调用已恢复',message)
        self.assertIn('故障实际发生时间',message)
        self.assertIn('须核对原回执',message)


if __name__=='__main__':unittest.main()
