from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from features.story_copy import generator, provider_gate, store
from features.tt_promotion import pub_copy


class SharedProviderIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for p in [patch.object(store, "ROOT", self.root), patch.object(store, "DB", self.root / "unused.db")]:
            p.start(); self.addCleanup(p.stop)
        self.facts = dict(key="slot-1", facts={"material": "A doctor arrives to save a patient."},
                          title="The Visitor", language="en")

    def test_tt_429_is_visible_to_shared_generator_without_second_upstream_call(self):
        error = generator.ProviderError("codex_generation_failed", {"httpStatusCode": 429, "retryAfterSeconds": 100})
        with patch.object(generator, "_run_request", side_effect=error) as call:
            before = time.time()
            with self.assertRaises(pub_copy.RateLimited) as caught:
                pub_copy.generate(self.facts)
            self.assertTrue(caught.exception.attempted)
            self.assertGreaterEqual(caught.exception.until, before + 100)
            with self.assertRaises(provider_gate.Deferred):
                generator.run_request("shared", "request", lambda x: None, {})
            self.assertEqual(call.call_count, 1)
        state = provider_gate.snapshot(self.root / "work")
        self.assertEqual((state["rate_limited"], state["active"]), (1, 0))

    def test_shared_capacity_wait_is_quiet_for_tt(self):
        with patch.object(provider_gate, "START_INTERVAL", 0):
            permits = [provider_gate.acquire(self.root / "work") for _ in range(2)]
            try:
                with patch.object(generator, "_run_request") as call:
                    with self.assertRaises(pub_copy.RateLimited) as caught:
                        pub_copy.generate(self.facts)
                    self.assertTrue(caught.exception.quiet)
                    self.assertFalse(caught.exception.attempted)
                    call.assert_not_called()
            finally:
                for p in permits: p.close()
