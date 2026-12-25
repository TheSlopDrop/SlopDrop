"""A second WiFi interface that can't start a network must not fail the transfer."""
import subprocess
import unittest

from slopdrop import android, core as ws

CAPS = {"mode": "shared", "iface": "wlan0", "ap": True, "sta": True, "freq": 5180, "base_type": "managed"}


class Helper:
    helper_ok = True

    def start(self, *args):
        return (self.helper_ok, "" if self.helper_ok else "driver refused")

    def __getattr__(self, name):            # stop/send/close
        return lambda *a, **kw: None


class FallbackTest(unittest.TestCase):
    def setUp(self):
        self.saved = {m: dict(vars(m)) for m in (android, ws)}
        self.ups = []

        def run(cmd):
            bad = "up" in cmd and cmd[cmd.index("ifname") + 1].startswith("wfs")
            if "up" in cmd:
                self.ups.append(cmd[cmd.index("ifname") + 1])
            return subprocess.CompletedProcess(cmd, 4 if bad else 0, "", "Connection activation failed" if bad else "")

        ws.run, ws.LinkHelper = run, Helper
        ws.wait_for_nm_device = lambda *a: None
        ws.active_wifi_connection = lambda *a: "Home WiFi"
        ws.derive_mac = lambda *a: "02:00:00:00:00:01"
        ws.status = lambda *a: None
        ws.shutil.which, self.which = lambda name: "/usr/bin/" + name, ws.shutil.which
        android._SECOND_INTERFACE_FAILED.clear()
        cfg = {}                                          # never touch the real settings file
        android.load_cfg, android.save_cfg = lambda: cfg, cfg.update

    def tearDown(self):
        ws.shutil.which = self.which
        for module, names in self.saved.items():
            vars(module).update(names)

    def host(self):
        link = android.TempLinkX(dict(CAPS))
        link.host("wfs-test", "password123", "169.254.1.1", ports=[47001], want5=True)
        return link

    def test_falls_back_when_the_network_will_not_start(self):
        link = self.host()
        self.assertEqual(link.kind, "pause")
        self.assertEqual(self.ups[-1], "wlan0")
        self.assertEqual(link.prev, "Home WiFi")          # reconnected afterwards
        restored = []
        ws.restore = restored.append
        link.close()
        self.assertEqual(restored, ["Home WiFi"])         # the normal WiFi really is brought back
        self.ups.clear()
        self.host()
        self.assertEqual(self.ups, ["wlan0"])             # second send goes straight there

    def test_remembers_the_channel_that_worked(self):
        cfg = {}
        android.load_cfg, android.save_cfg = lambda: cfg, cfg.update
        real = ws.run

        def only_24ghz(cmd):
            if "add" in cmd:
                only_24ghz.band = cmd[cmd.index("802-11-wireless.band") + 1]
            if "up" in cmd:
                self.ups.append(only_24ghz.band)
                return subprocess.CompletedProcess(cmd, 0 if only_24ghz.band == "bg" else 4, "", "")
            return real(cmd)

        ws.run = only_24ghz
        caps = dict(CAPS, mode="free")
        for _ in range(2):
            self.ups.clear()
            android.TempLinkX(dict(caps)).host("wfs-test", "password123", "169.254.1.1", want5=True)
        self.assertEqual(self.ups, ["bg"])                # no time wasted on refused channels again

    def test_falls_back_when_the_interface_is_refused(self):
        Helper.helper_ok = False
        try:
            self.assertEqual(self.host().kind, "pause")
        finally:
            Helper.helper_ok = True


if __name__ == "__main__":
    unittest.main()
