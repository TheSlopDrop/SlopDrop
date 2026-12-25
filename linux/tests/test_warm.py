"""Network prepared before the receiver is picked: offer format, hand-over and release."""
import tempfile
import time
import unittest
from pathlib import Path

import sim
from slopdrop import android as a, core as ws, warm


class WarmTest(unittest.TestCase):
    def setUp(self):
        self.saved = {m: dict(vars(m)) for m in (a, ws)}
        sim.install()
        self.hosted, self.closed = [], []
        test = self

        class Link(sim.Link):
            def host(s, *args, **kw):
                s.host_freq = 5180
                test.hosted.append(s)

            def close(s):
                test.closed.append(s)

        a.TempLinkX, a.my_five = Link, lambda: True

    def tearDown(self):
        warm.WARM.cancel()
        for module, names in self.saved.items():
            vars(module).update(names)

    def test_offer_carries_channel_and_old_form_still_reads(self):
        for freq in (None, 2437, 5180):
            m = a.wire_decode(a.wire_encode(a.T_OFFER, "00112233", "aabbccddeeff", a.P_PC, "laptop", five=True, freq=freq))
            self.assertEqual((m["freq"], m["name"], m["plat"]), (freq, "laptop", a.P_PC))

    def test_send_uses_the_network_already_up(self):
        warm.WARM.start()
        time.sleep(0.2)
        self.assertEqual(len(self.hosted), 1)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "f"
            path.write_bytes(b"x" * 100000)
            sim_five = {"f": path}
            sim.once(sim_five, five=True)
        self.assertEqual(len(self.hosted), 1)             # not set up a second time
        self.assertEqual(a.wire_decode(sim.AIR[0])["freq"], 5180)
        self.assertEqual(self.closed, self.hosted)        # and released afterwards

    def test_offer_does_not_wait_for_a_slow_network(self):
        Slow, on_air = a.TempLinkX, []

        class Late(Slow):
            def host(s, *args, **kw):
                time.sleep(2)
                super().host(*args, **kw)

        a.TempLinkX = Late
        real = sim.Advert.start
        sim.Advert.start = lambda s, p: (on_air.append(time.time()), real(s, p))
        try:
            warm.WARM.start()
            with tempfile.TemporaryDirectory() as d:
                path = Path(d) / "f"
                path.write_bytes(b"x")
                began = time.time()
                sim.once({"f": path}, five=True)
        finally:
            sim.Advert.start = real
        self.assertLess(on_air[0] - began, 0.5)           # offer out while the network was still starting
        self.assertEqual(len(self.hosted), 1)

    def test_released_when_not_used(self):
        warm.WARM.start()
        time.sleep(0.2)
        warm.WARM.cancel()
        self.assertEqual(self.closed, self.hosted)
        warm.WARM.start()
        time.sleep(0.2)
        self.assertIsNone(warm.WARM.take({"plat": 1}))    # a phone: give the adapter back first
        self.assertEqual(len(self.closed), 2)


if __name__ == "__main__":
    unittest.main()
