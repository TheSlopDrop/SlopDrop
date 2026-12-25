"""The real PC-to-PC sender and receiver together (radios simulated), plus the network search loop."""
import subprocess
import tempfile
import unittest
from pathlib import Path

import sim
from slopdrop import android, core as ws


class SearchTest(unittest.TestCase):
    def test_finds_network_without_a_blocking_full_scan(self):
        calls = []

        def run(cmd):
            calls.append(cmd)
            seen = "list" in cmd and sum("list" in c for c in calls) >= 3      # appears on the third look
            return subprocess.CompletedProcess(cmd, 0, "wfs-test:2437\n" if seen else "", "")

        old = ws.run, ws.wifi_devices
        ws.run, ws.wifi_devices = run, lambda: [("wlan0", "connected")]
        try:
            self.assertEqual(android.find_network("wfs-test", 5), 2437)
        finally:
            ws.run, ws.wifi_devices = old
        self.assertTrue(all(c[-2:] == ["--rescan", "no"] for c in calls if "list" in c))


class SessionTest(unittest.TestCase):
    def test_whole_transfer_repeatedly(self):
        saved = {m: dict(vars(m)) for m in (android, ws)}
        sim.install()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "photo.bin"
                path.write_bytes(bytes(range(256)) * 4000)
                for _ in range(20):
                    sim.once({"photo.bin": path, })
        finally:
            for module, names in saved.items():
                vars(module).update(names)


if __name__ == "__main__":
    unittest.main()
