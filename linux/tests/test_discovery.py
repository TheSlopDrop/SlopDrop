"""A receiver that sits still must show up and stay listed."""
import time
import unittest

from slopdrop import android as a

MAC = "AA:BB:CC:DD:EE:FF"


class DiscoveryTest(unittest.TestCase):
    def setUp(self):
        self.data = a.wire_encode(a.T_RX, "00112233", None, a.P_PC, "laptop", True)
        self.scan = a.BleListener()

    def test_heard_again_with_an_unchanged_signal(self):
        self.scan._update({MAC: (-60, self.data)}, baseline=True)          # already known: not "present" yet
        self.scan._update({MAC: (-60, self.data)})
        self.assertEqual(self.scan.peers(), [])
        self.scan._note(f"[CHG] Device {MAC} ManufacturerData.Key: 0x5753")
        self.scan._update({MAC: (-60, self.data)})                         # same reading, but just heard
        self.assertEqual([p["name"] for p in self.scan.peers()], ["laptop"])

    def test_empty_list_restarts_discovery(self):
        sent = []
        self.scan._write = sent.append
        self.scan._rescan_if_empty()
        self.scan._empty_since = time.time() - 7
        self.scan._rescan_if_empty()
        self.assertEqual(sent, ["scan off", "scan on"])


if __name__ == "__main__":
    unittest.main()
