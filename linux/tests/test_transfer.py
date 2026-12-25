"""Run from linux/:  PYTHONPATH=src python3 -m unittest discover tests"""
import socket
import tempfile
import threading
import unittest
from pathlib import Path

from slopdrop import android, core as ws


def transfer(sources, dest):
    """Send {name: path} over a real TCP socket into dest. Returns the receiver's error, if any."""
    server = socket.create_server(("127.0.0.1", 0))
    out = socket.create_connection(server.getsockname())
    inc, _ = server.accept()
    failed = []

    def receive():
        try:
            android._recv_stream(inc, dest)
        except Exception as e:
            failed.append(e)
            inc.close()

    t = threading.Thread(target=receive, daemon=True)
    t.start()
    try:
        android._send_stream(out, sources, sum(p.stat().st_size for p in sources.values()))
    finally:
        out.close()
        t.join(30)
        inc.close()
        server.close()
    return failed


class TransferTest(unittest.TestCase):
    def setUp(self):
        ws.HOOKS.update(progress=lambda *a: None, status=lambda t: None, message=lambda t: None)
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def check(self, shapes):
        sources = {}
        for i, (name, size) in enumerate(shapes):
            path = self.root / f"src{i}"
            path.write_bytes((bytes(range(256)) * (size // 256 + 1))[i % 256:][:size].ljust(size, b"\0"))
            sources[name] = path
        dest = self.root / "out"
        self.assertEqual(transfer(sources, dest), [])
        for name, path in sources.items():
            self.assertEqual((dest / name).read_bytes(), path.read_bytes(), name)

    def test_empty_and_tiny(self):
        self.check([("empty", 0), ("one", 1), ("also empty", 0)])

    def test_batch_boundaries(self):
        s, c = android.SMALL_FILE, android.CHUNK
        self.check([(f"f{i}", n) for i, n in enumerate((s - 1, s, s + 1, c - 1, c, c + 1))])

    def test_many_small_then_large(self):
        self.check([(f"s{i}", 3000 + i) for i in range(1500)] + [("big", 40 << 20), ("last", 7)])

    def test_folders_and_unicode(self):
        self.check([("dir/sub/héllo wörld.txt", 100), ("dir/日本語.bin", 5000), ("dir/sub/x", 0)])


if __name__ == "__main__":
    unittest.main()
