import unittest
from types import SimpleNamespace
from unittest.mock import patch

from features.pipeline_dispatch import node_io


class NodeIOTests(unittest.TestCase):
    def test_rates_require_consecutive_samples_on_same_interface(self):
        counters = [("eth0", 100, 100), ("eth0", 400, 100), ("eth0", 5, 2),
                    ("eth1", 1000, 0), None, ("eth1", 100, 100)]
        sampler = node_io.NodeIOSampler("/")
        with patch.object(node_io, "network_counters", side_effect=counters), \
             patch.object(node_io.time, "monotonic", side_effect=[1, 3, 5, 7, 11]), \
             patch.object(node_io, "disk_metrics", return_value={}):
            self.assertEqual(sampler.sample(), {})
            self.assertEqual(sampler.sample(), {"network_rx_bps": 1200, "network_tx_bps": 0})
            for _ in range(4):
                self.assertEqual(sampler.sample(), {})

    def test_disk_deduplication_and_reserved_space(self):
        stats = SimpleNamespace(f_frsize=4096, f_blocks=100, f_bfree=40, f_bavail=30)
        with patch.object(node_io.os, "statvfs", return_value=stats, create=True), \
             patch.object(node_io, "network_counters", side_effect=OSError):
            for data_device in (1, 2):
                with self.subTest(data_device=data_device), patch.object(node_io.os, "stat",
                        side_effect=lambda path: SimpleNamespace(st_dev=1 if path == "/" else data_device)):
                    result = node_io.NodeIOSampler("/work").sample()
                    self.assertEqual(result["root_disk_used_bytes"], 60 * 4096)
                    self.assertEqual(result["root_disk_total_bytes"], 100 * 4096)
                    self.assertEqual(result["root_disk_percent"], 66.7)
                    self.assertEqual("data_disk_percent" in result, data_device != 1)
                    self.assertNotIn("network_tx_bps", result)
