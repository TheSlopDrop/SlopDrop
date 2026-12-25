"""Two PCs in one process: the real sender and receiver code, with instant stand-ins for Bluetooth and WiFi.
What it measures is therefore only the delay the SOFTWARE adds. Run from linux/: PYTHONPATH=src python3 tests/sim.py"""
import socket
import tempfile
import threading
import time
from pathlib import Path

from slopdrop import android as a, core as ws

AIR = []


class Advert:
    def start(self, payload):
        AIR.append(payload)

    def stop(self):
        pass


class Link:
    iface, band, host_freq = "lo", "", 2412

    def __init__(self, *args, **kw):
        pass

    def host(self, *args, **kw):
        pass

    def close(self):
        pass


def install():
    derive = a.derive_x
    a.derive_x = lambda *args: dict(derive(*args), host_ip="127.0.0.1", join_ip="127.0.0.1", host_ips=["127.0.0.1"])
    a.BleAdvert, a.TempLinkX = Advert, Link
    a.find_network = lambda *args, **kw: 2412
    a.join_fast = lambda *args, **kw: Link()
    a.needs_pause = lambda *args: False
    ws.local_caps = lambda: {}
    ws.norm_caps = lambda caps: {"mode": "free", "ap": True, "sta": True, "base_type": "managed", "freq": 2412}
    ws.host_plan = lambda caps: False
    ws.bt_forget = lambda mac: None


def once(files, five=False):
    """One whole transfer. Returns (seconds until the Accept question, seconds from Accept to both sides done)."""
    AIR.clear()
    marks = {}

    def confirm(question, *args, **kw):
        marks["asked"] = time.time()
        return True

    ws.HOOKS.update(confirm=confirm, progress=lambda *x: None, status=lambda t: None, message=lambda t: None)
    with tempfile.TemporaryDirectory() as tmp:
        out, result = Path(tmp), []

        def receive():
            while not AIR:
                time.sleep(0.005)
            m = a.wire_decode(AIR[0])
            hit = {"salt": m["salt"], "plat": m["plat"], "sender": m["name"], "mac": None, "five": m["five"], "freq": None}
            result.append(a.receive_session_x(hit, out))

        t = threading.Thread(target=receive, daemon=True)
        t.start()
        start = time.time()
        total = sum(p.stat().st_size for p in files.values())
        a.do_send_x({"name": "other-pc", "rid": "00112233", "plat": a.P_PC, "five": five}, files, "this-pc", total)
        sent = time.time()
        t.join(20)
        done = time.time()
        for name, path in files.items():
            assert (out / name).read_bytes() == path.read_bytes(), f"{name} differs ({result})"
    return marks["asked"] - start, sent - marks["asked"], done - marks["asked"]


if __name__ == "__main__":
    install()
    with tempfile.TemporaryDirectory() as src:
        path = Path(src) / "photo.bin"
        path.write_bytes(bytes(2_000_000))
        for i in range(5):
            asked, sender, both = once({"photo.bin": path})
            print(f"run {i + 1}: Accept shown {asked:.2f}s | after Accept: sender done {sender:.2f}s, receiver done {both:.2f}s")
