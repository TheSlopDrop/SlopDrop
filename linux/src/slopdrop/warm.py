"""PC to PC: start our network as soon as files are chosen, before anyone is picked. The network's name, password,
port and addresses all come from a random seed, so it needs no receiver; the seed goes out in the offer later."""
import secrets
import threading
import time

from . import android as a, core as ws

IDLE = 180          # seconds: don't hold the WiFi for ever if nobody is picked


class Warm:
    def __init__(self):
        self.lock = threading.Lock()
        self.job = None

    def start(self):
        with self.lock:
            if self.job:
                return
            seed = secrets.token_hex(6)         # fixed now, so the offer never waits for the network
            job = self.job = {"cancel": False, "done": threading.Event(), "tmp": None, "seed": seed,
                              "link": a.derive_x(seed, a.P_PC, a.P_PC)}
            job["thread"] = threading.Thread(target=self._host, args=(job,), daemon=True)
            job["thread"].start()
            job["timer"] = threading.Timer(IDLE, self.cancel)
            job["timer"].daemon = True
            job["timer"].start()

    def _host(self, job):
        tmp = None
        try:
            caps = ws.local_caps()
            link, five = job["link"], a.my_five()
            tmp = a.TempLinkX(caps, allow_pause=ws.host_plan(caps))
            tmp.host(link["ssid"], link["psk"], link["host_ip"], ports=[link["port"]], want5=five)
            job["tmp"] = tmp
        except Exception as e:                      # sending will set up the usual way and report errors
            ws.dbg(f"could not prepare the network early: {e}")
            if tmp:
                tmp.close()
        finally:
            job["done"].set()
            if job["cancel"] and job["tmp"]:
                job["tmp"].close()

    def _pop(self):
        with self.lock:
            job, self.job = self.job, None
        if job:
            job["timer"].cancel()
        return job

    def cancel(self):
        """Give the network (and the normal WiFi) back."""
        job = self._pop()
        if not job:
            return
        job["cancel"] = True
        if job["done"].is_set() and job["tmp"]:
            job["tmp"].close()

    def take(self, peer):
        """The prepared network for this receiver, or None. The caller then owns (and closes) it."""
        if peer.get("plat") != a.P_PC:
            job = self.job
            self.cancel()
            if job:
                job["done"].wait(45)                # the adapter must be free before going on
            return None
        return self._pop()                          # does not wait: see wait()

    def wait(self, job, peer):
        """The prepared link once it is up, or None if it can't be used."""
        try:
            end = time.time() + 60
            while not job["done"].wait(0.1) and time.time() < end:
                pass                                # short waits, so Cancel gets through
        except BaseException:
            job["cancel"] = True
            if job["done"].is_set() and job["tmp"]:
                job["tmp"].close()
            raise
        tmp = job["tmp"]
        if tmp and (tmp.host_freq or 0) > 3000 and not peer.get("five"):
            tmp.close()                             # they can't see 5 GHz: set up again
            return None
        return tmp


WARM = Warm()
