import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from features.story_copy import generator, provider_gate as gate, store


class ProviderGateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.clock = patch.object(gate.time, "time", return_value=1000).start()
        self.addCleanup(patch.stopall)
        patch.object(gate.random, "uniform", return_value=2).start()
        patch.object(store, "ROOT", self.root).start()

    def get(self):
        return gate.acquire(self.root / "work")

    def state(self):
        return gate.snapshot(self.root / "work")

    def test_combined_limit_spacing_and_live_requests_never_expire(self):
        one = self.get()
        self.addCleanup(one.close)
        with self.assertRaises(gate.Deferred) as err:
            self.get()
        self.assertEqual(err.exception.reason, "spacing")
        self.clock.return_value = 1002
        two = self.get()
        self.addCleanup(two.close)
        self.clock.return_value = 99999
        with self.assertRaises(gate.Deferred) as err:
            self.get()
        self.assertEqual(err.exception.reason, "busy")
        self.assertEqual(self.state()["active"], 2)
        one.close()
        three = self.get()
        three.close()

    def test_shared_cooldown_late_success_single_probe_and_three_success_recovery(self):
        old = self.get()
        self.clock.return_value = 1002
        limited = self.get()
        until = limited.rate_limit(75)
        self.assertEqual(until, 1079)
        limited.close()
        old.success()
        self.assertEqual(self.state()["successes"], 0)
        self.clock.return_value = until + 1
        with self.assertRaises(gate.Deferred):
            self.get()  # An older in-flight request still owns the remaining slot.
        old.close()
        for n in range(3):
            self.clock.return_value = until + 1 + n * 3
            probe = self.get()
            self.clock.return_value += 2
            with self.assertRaises(gate.Deferred) as err:
                self.get()
            self.assertEqual(err.exception.reason, "busy")
            probe.success()
            probe.close()
            self.assertEqual(self.state()["limit"], 1 if n < 2 else 2)

    def test_simultaneous_429_advances_once_and_new_probe_doubles(self):
        first = self.get()
        self.clock.return_value = 1002
        second = self.get()
        self.assertEqual(first.rate_limit(0), 1034)
        self.assertEqual(second.rate_limit(0), 1034)
        first.close(); second.close()
        self.assertEqual(self.state()["delay"], 30)
        self.clock.return_value = 1035
        probe = self.get()
        self.assertEqual(probe.rate_limit(0), 1097)
        probe.close()
        self.assertEqual(self.state()["delay"], 60)

    def test_failure_resets_recovery_streak_and_seed_retains_long_retry_after(self):
        gate.seed_cooldown(self.root / "work", 1600, 300)
        self.clock.return_value = 1601
        probe = self.get(); probe.success(); probe.close()
        self.clock.return_value = 1604
        probe = self.get(); probe.failure(); probe.close()
        self.assertEqual(self.state()["successes"], 0)
        self.clock.return_value = 1607
        probe = self.get()
        self.assertEqual(probe.rate_limit(1000), 2609)
        probe.close()

    def test_generator_persists_real_429_but_local_wait_never_calls_provider(self):
        error = generator.ProviderError("codex_generation_failed", {"httpStatusCode": 429})
        with patch.object(generator, "_run_request", side_effect=error) as runner:
            with self.assertRaises(generator.ProviderError):
                generator.run_request("i", "r", lambda x: None, {})
            self.assertEqual(error.provider_gate_until, 1032)
            with self.assertRaises(gate.Deferred):
                generator.run_request("i", "r", lambda x: None, {})
            self.assertEqual(runner.call_count, 1)
        self.assertEqual(self.state()["active"], 0)

    def test_concurrent_clients_share_two_slots(self):
        patch.object(gate, "START_INTERVAL", 0).start()
        active = peak = completed = 0
        lock = threading.Lock()
        def request(_):
            nonlocal active, peak, completed
            for _ in range(300):
                try:
                    permit = self.get()
                except gate.Deferred:
                    time.sleep(.002)
                    continue
                with lock:
                    active += 1; peak = max(peak, active)
                time.sleep(.01)
                with lock:
                    active -= 1; completed += 1
                permit.success(); permit.close()
                return
            raise AssertionError("request starved")
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(request, range(16)))
        self.assertLessEqual(peak, 2)
        self.assertEqual(completed, 16)

    def test_capacity_fallback_obeys_spacing_and_reaches_selected_model(self):
        error = generator.ProviderError("codex_generation_failed", {"codexErrorInfo": "serverOverloaded"})
        def sleep(seconds):
            self.clock.return_value += seconds
        with patch.object(generator, "_run_request", side_effect=[error, None]) as call:
            with self.assertRaises(generator.ProviderError):
                generator.run_request("i", "r", lambda x: None, {})
            with patch.object(generator.time, "sleep", side_effect=sleep):
                generator.run_request("i", "r", lambda x: None, {}, model=generator.CAPACITY_FALLBACK_MODEL)
            self.assertEqual(call.call_count, 2)
            self.assertEqual(call.call_args.kwargs["model"], generator.CAPACITY_FALLBACK_MODEL)
        self.assertEqual(self.state()["started"], 2)
        self.assertEqual(self.state()["rate_limited"], 0)

    @unittest.skipUnless(os.name == "posix", "Linux production permit inheritance")
    def test_child_keeps_permit_after_parent_descriptor_closes(self):
        gate.seed_cooldown(self.root / "work", 1001, 30)
        self.clock.return_value = 1002
        permit = self.get()
        child = subprocess.Popen([sys.executable, "-c", "import sys; print('ready',flush=True);sys.stdin.read(1)"],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                 **permit.subprocess_options)
        self.addCleanup(lambda: child.poll() is None and child.kill())
        self.assertEqual(child.stdout.readline().strip(), "ready")
        os.close(permit.fd)  # Abrupt owner exit, deliberately without LOCK_UN.
        permit.fd = None
        self.clock.return_value = 99999
        with self.assertRaises(gate.Deferred):
            self.get()
        child.communicate("x", timeout=5)
        recovered = self.get(); recovered.close()


if __name__ == "__main__":
    unittest.main()
