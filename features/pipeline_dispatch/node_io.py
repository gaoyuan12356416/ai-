"""Local filesystem capacity and throughput on the default network interface."""
import os
from pathlib import Path
import time


def disk_metrics(path, prefix):
    stats = os.statvfs(path)
    unit = stats.f_frsize
    used = stats.f_blocks - stats.f_bfree
    usable = used + stats.f_bavail
    if not unit or not usable:
        return {}
    return {
        prefix + "_used_bytes": used * unit,
        prefix + "_total_bytes": stats.f_blocks * unit,
        # Match df's treatment of reserved blocks.
        prefix + "_percent": round(100 * used / usable, 1),
    }


def network_counters():
    routes = []
    for line in Path("/proc/net/route").read_text().splitlines()[1:]:
        row = line.split()
        if len(row) >= 8 and row[1] == row[7] == "00000000" and int(row[3], 16) & 1:
            routes.append((int(row[6]), row[0]))
    if not routes:
        return None
    _, interface = min(routes)
    stats = Path("/sys/class/net") / interface / "statistics"
    return interface, int((stats / "rx_bytes").read_text()), int((stats / "tx_bytes").read_text())


class NodeIOSampler:
    def __init__(self, state_root):
        self.state_root = state_root
        self.previous_network = None

    def sample(self):
        metrics = {}
        try:
            metrics.update(disk_metrics("/", "root_disk"))
        except OSError:
            pass
        try:
            if os.stat(self.state_root).st_dev != os.stat("/").st_dev:
                metrics.update(disk_metrics(self.state_root, "data_disk"))
        except OSError:
            pass

        previous = self.previous_network
        self.previous_network = None
        try:
            counters = network_counters()
        except (OSError, ValueError):
            return metrics
        if counters is None:
            return metrics
        interface, rx, tx = counters
        now = time.monotonic()
        self.previous_network = (now, interface, rx, tx)
        if previous is not None:
            elapsed = now - previous[0]
            if interface == previous[1] and elapsed > 0 and rx >= previous[2] and tx >= previous[3]:
                metrics["network_rx_bps"] = round((rx - previous[2]) * 8 / elapsed)
                metrics["network_tx_bps"] = round((tx - previous[3]) * 8 / elapsed)
        return metrics
