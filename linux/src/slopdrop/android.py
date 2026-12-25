"""
android.py - Linux PC <-> Android phone (and Linux <-> Linux) support. Importing this module plugs the
Bluetooth-LE discovery and phone-capable send/receive flow into core.py.
"""
import hashlib
import hmac
import json
import os
import queue
import re
import select
import secrets
import shutil
import socket
import struct
import sys
import subprocess
import threading
import time
from pathlib import Path

from . import core as ws

MFR_ID = 0x5753          # "WS" - manufacturer id used in the advertisement
T_RX, T_OFFER = 1, 2     # message types: "I'm a receiver" / "I'm sending to receiver <rid>"
P_ANDROID, P_PC, P_MAC = 1, 2, 4   # platform (low nibble of the platform byte)
JOINERS = (P_MAC,)   # devices that can only JOIN a Wi-Fi network (they can't create one): a Mac
SVC_UUID = "5a1d0001-7a31-4c1e-9d3e-6a6c6f6e7731"   # the GATT service (Macs advertise it: they can't send manufacturer data)
F_5G = 0x10              # platform byte flag: this device can use 5 GHz
STATE = {"listener": None}
ws.WATCH_INTERVAL = 0.3  # the receiver looks for offers 3x a second (was every 3 s)


# ==========================================================================
# settings: device name and save folder, remembered between runs
# ==========================================================================
CFG = Path.home() / ".config" / "slopdrop" / "config.json"
# settings from the previous name ("WiFi Share") are carried over once
_OLD_CFG = Path.home() / ".config" / "wifishare" / "config.json"
try:
    if not CFG.exists() and _OLD_CFG.exists():
        CFG.parent.mkdir(parents=True, exist_ok=True)
        CFG.write_text(_OLD_CFG.read_text())
except OSError:
    pass
_real_hostname = socket.gethostname


def load_cfg():
    try:
        return json.loads(CFG.read_text())
    except Exception:
        return {}


def save_cfg(update):
    cfg = load_cfg()
    cfg.update(update)
    try:
        CFG.parent.mkdir(parents=True, exist_ok=True)
        CFG.write_text(json.dumps(cfg))
    except OSError as e:
        ws.dbg(f"couldn't save settings: {e}")


def my_name():
    return (load_cfg().get("name") or _real_hostname() or "computer").strip()


def my_recv_dir():
    d = load_cfg().get("dir")
    if d:
        try:
            p = Path(d).expanduser()
            p.mkdir(parents=True, exist_ok=True)
            return p
        except OSError:
            pass
    return _orig_recv_dir()


_orig_recv_dir = ws.default_recv_dir


# ==========================================================================
# wire format (identical to the Android app)
#   receiver: [0x57][1][rid 4][platform][name <=16 bytes]
#   offer:    [0x57][2][rid 4][salt 6][platform][name <=10 bytes]
# ==========================================================================
def _fit(name, limit):
    return name.encode("utf-8", "ignore")[:limit].decode("utf-8", "ignore").encode("utf-8")


FCH = 0x40                   # offer flag: the network is already up, on the channel in the next byte
_FREQS = [2407 + 5 * c for c in range(1, 14)] + [5000 + 5 * c for c in (36, 40, 44, 48, 149, 153, 157, 161, 165)]
_HINTED = {}                 # network name -> channel frequency, learned from an offer


def wire_encode(mtype, rid, salt, plat, name, five=False, freq=None):
    pb = bytes([plat | (F_5G if five else 0)])
    head = bytes([0x57, mtype]) + bytes.fromhex(rid)
    if mtype == T_RX:
        return head + pb + _fit(name, 16)
    if freq in _FREQS:
        return head + bytes.fromhex(salt) + bytes([pb[0] | FCH, _FREQS.index(freq) + 1]) + _fit(name, 9)
    return head + bytes.fromhex(salt) + pb + _fit(name, 10)


def wire_decode(b):
    if not b or len(b) < 7 or b[0] != 0x57:
        return None
    t = b[1]
    if t == T_RX:
        salt, pb, nm = "", b[6], b[7:]
    elif t == T_OFFER and len(b) >= 13:
        salt, pb, nm = b[6:12].hex(), b[12], b[13:]
    else:
        return None
    freq = None
    if t == T_OFFER and pb & FCH and nm:
        freq, nm = (_FREQS[nm[0] - 1] if 0 < nm[0] <= len(_FREQS) else None), nm[1:]
    name = "".join(c for c in nm.decode("utf-8", "ignore") if c.isprintable()).strip()
    return {"type": t, "rid": b[2:6].hex(), "salt": salt, "plat": pb & 0x0F, "five": bool(pb & F_5G), "freq": freq,
            "name": name or "Device"}


_ROW = re.compile(r"^\s*((?:[0-9a-fA-F]{2}(?: |$)){1,16})")


def parse_mfr(text):
    """Pull our manufacturer data out of `bluetoothctl info` output (a hexdump)."""
    lines = ws.ANSI.sub("", text).splitlines()
    for i, line in enumerate(lines):
        if "ManufacturerData.Key:" in line and "0x5753" in line.lower():
            j = i + 1
            if j < len(lines) and "ManufacturerData.Value" in lines[j]:
                data, j = [], j + 1
                while j < len(lines):
                    m = _ROW.match(lines[j])
                    if not m:
                        break
                    data += [int(x, 16) for x in m.group(1).split()]
                    j += 1
                return bytes(data)
    return None


# ==========================================================================
# link parameters: both ends compute the same thing from (rid, salt) - nothing is typed or sent
# ==========================================================================
_STATIC = {"bad": False}      # set once a phone didn't answer to a fixed address: ask for one instead from then on


def derive_x(seed, sender_plat, receiver_plat):
    """Everything both ends need, worked out from the 6-byte seed the SENDER picked (it travels in the
    Bluetooth offer). 'host' = who creates the temporary Wi-Fi network: an Android phone whenever one is
    involved (its Wi-Fi Direct group runs next to its normal Wi-Fi); two PCs: the sender."""
    def h(label):
        return hmac.new(b"wifishare-v4", f"{label}:{seed}".encode(), hashlib.sha256).hexdigest()

    n = int(seed[4:8], 16)
    d = {"salt": seed, "psk": h("psk")[:20], "token": h("token")[:20],
         "port": 47000 + int(seed[:4], 16) % 1000}
    tag = h("ssid")[:8]
    if sender_plat == P_PC and receiver_plat == P_PC:
        x = 30 + n % 200              # private link-local addresses, no DHCP needed
        d.update(ssid="wfs-" + tag, host="sender", host_ip=f"169.254.{x}.1", join_ip=f"169.254.{x}.2", dhcp=False,
                 static=False)
    elif sender_plat in JOINERS or receiver_plat in JOINERS:
        # an Mac can only JOIN a network: the other device (Android phone or this PC) creates it, with DHCP
        d.update(ssid="DIRECT-ws-" + tag, host="sender" if receiver_plat in JOINERS else "receiver",
                 host_ip="192.168.49.1", join_ip=None, dhcp=True, static=False, serve_dhcp=True)
    else:
        d.update(ssid="DIRECT-ws-" + tag, host="sender" if sender_plat == P_ANDROID else "receiver",
                 host_ip="192.168.49.1", join_ip=None, dhcp=True, static=False)
        if not _STATIC["bad"]:
            # An Android Wi-Fi Direct group is 192.168.49.0/24 with the phone at .1, and accepts any address in it. Taking
            # one ourselves (high in the range, away from where its DHCP hands out) means there is no lease to wait for:
            # asking for one added several seconds, sometimes far more. If a phone uses another range, reach() notices
            # and falls back to asking.
            d.update(join_ip=f"192.168.49.{100 + n % 150}", dhcp=False, static=True)
    return d


def new_link_x(receiver_plat):
    routes = ws.run(["ip", "-4", "route"]).stdout
    for _ in range(120):
        d = derive_x(secrets.token_hex(6), P_PC, receiver_plat)
        if d["host"] == "receiver":
            return d
        if d["host_ip"].rsplit(".", 1)[0] + "." in routes or not ws.port_free(d["port"]):
            continue
        return d
    raise ws.ShareError("Couldn't find a free network address on this computer.")


_FIVE = {"t": 0.0, "v": False}


def _nm_5ghz():
    """What NetworkManager says the WiFi hardware supports: True / False / None (unknown)."""
    seen = None
    for iface, _ in ws.wifi_devices():
        v = ws.run(["nmcli", "-g", "WIFI-PROPERTIES.5GHZ", "device", "show", iface]).stdout.strip().lower()
        if v == "yes":
            return True
        if v == "no":
            seen = False
    return seen


def _iw_5ghz():
    """Usable 5 GHz channels according to `iw` (channels the country setting disables don't count)."""
    if not shutil.which("iw"):
        return None
    out = ws.run(["iw", "list"]).stdout
    return any(re.search(r"\b5[1-8]\d\d(?:\.\d+)? MHz", line) and "disabled" not in line
               for line in out.splitlines())


def radio_five():
    """Can this computer use 5 GHz? If this says no, a phone drops to 2.4 GHz, which is about half the speed,
    so it must not say no just because a tool is missing: use `iw` when installed, else NetworkManager."""
    if time.time() - _FIVE["t"] < 60:
        return _FIVE["v"]
    nm, iw = _nm_5ghz(), _iw_5ghz()
    ok = iw if iw is not None else bool(nm)
    ws.dbg(f"5 GHz usable: {ok} (NetworkManager says {nm}, iw says {iw})")
    _FIVE.update(t=time.time(), v=ok)
    return ok


_orig_local_caps = ws.local_caps
_CAPS = {"t": 0.0, "v": None, "busy": False}
CAPS_TTL = 12


def _caps_cached(force=False):
    """local_caps() with a short-lived cache; forced=recompute. The cache is dropped whenever a link is built or torn down."""
    now = time.time()
    if not force and _CAPS["v"] is not None and now - _CAPS["t"] < CAPS_TTL:
        return dict(_CAPS["v"])
    v = _orig_local_caps()
    _CAPS["v"], _CAPS["t"] = v, time.time()
    return dict(v)


def warm_caps():
    """Refresh the hardware description in the background (the window calls this while it is looking for devices)."""
    if _CAPS["busy"] or time.time() - _CAPS["t"] < CAPS_TTL / 2:
        return
    _CAPS["busy"] = True

    def work():
        try:
            _caps_cached(force=True)
        except Exception as e:
            ws.dbg(f"caps refresh: {e!r}")
        finally:
            _CAPS["busy"] = False

    threading.Thread(target=work, daemon=True).start()


ws.local_caps = _caps_cached
ws.warm_caps = warm_caps


BANDS = ("auto", "5", "2")
BAND_NAMES = {"auto": "Auto", "5": "5 GHz", "2": "2.4 GHz"}


def band_pref():
    """The Wi-Fi band setting from the window: auto / 5 / 2 (saved in the config file)."""
    v = str(load_cfg().get("band", "auto"))
    return v if v in BANDS else "auto"


def my_five(caps=None):
    """Do we tell the other device that this computer can use 5 GHz? (A phone only creates a 5 GHz network
    when the computer says yes.)  auto = what the radio reports; 5 GHz = always say yes (use it when the
    detection is wrong); 2.4 GHz = always say no."""
    b = band_pref()
    if b == "2":
        return False
    if b == "5":
        ws.dbg("band setting: 5 GHz (claiming 5 GHz regardless of detection)")
        return True
    return radio_five()


# ==========================================================================
# Bluetooth LE: advertise and listen (nothing is ever connected or paired)
# ==========================================================================
_FAST_ADVERT = [True]       # cleared if this BlueZ rejects the shorter interval


class BleAdvert:
    def __init__(self):
        self.proc = None
        self.stopped = False

    def start(self, payload):
        try:
            return self._start(payload)
        except Exception:
            if not _FAST_ADVERT:
                raise
            _FAST_ADVERT.clear()          # try again at the normal broadcast rate
            return self._start(payload)

    def _start(self, payload):
        data = " ".join(f"0x{b:02x}" for b in payload)
        script = ["menu advertise", f"manufacturer 0x{MFR_ID:04x} {data}",
                  *(["interval 100 150"] if _FAST_ADVERT else []), "back", "advertise on"]
        err = ""
        for attempt in range(2):
            prefix = [] if attempt == 0 else ws.privilege_prefix()
            if prefix is None:
                break
            ok, err = self._try(prefix, script)
            if ok:
                return
        raise ws.ShareError("Couldn't broadcast over Bluetooth LE" + (f" ({err})" if err else "") + ".")

    def _try(self, prefix, script):
        try:
            p = subprocess.Popen(prefix + ["bluetoothctl"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, text=True, bufsize=1)
        except OSError as e:
            return False, str(e)
        lines = queue.Queue()

        def reader():
            for l in p.stdout:
                lines.put(ws.ANSI.sub("", l).strip())
            lines.put(None)

        threading.Thread(target=reader, daemon=True).start()
        try:
            for c in script:
                p.stdin.write(c + "\n")
                p.stdin.flush()
                time.sleep(0.1)
        except OSError:
            pass
        end, err = time.time() + 3, ""
        while time.time() < end:
            try:
                l = lines.get(timeout=0.3)
            except queue.Empty:
                continue
            if l is None:
                err = err or "bluetoothctl closed"
                break
            ws.dbg(f"advertise: {l}")
            low = l.lower()
            if _FAST_ADVERT and ("interval" in low and ("invalid" in low or "failed" in low) or "invalid command" in low):
                _FAST_ADVERT.clear()          # not supported here: carry on at the normal rate
                continue
            if "failed" in low or "invalid" in low:
                err = l
                break
            if "registered" in low and "advertis" in low:
                break
        if err or self.stopped:
            self._kill(p)
            return (False, err) if err else (True, "")
        self.proc = p
        return True, ""

    @staticmethod
    def _kill(p):
        try:
            p.stdin.close()
            p.wait(timeout=5)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass

    def stop(self):
        self.stopped = True
        p, self.proc = self.proc, None
        if p:
            try:
                p.stdin.write("advertise off\nexit\n")
                p.stdin.flush()
            except Exception:
                pass
            self._kill(p)


# ---- reading BlueZ's list of seen devices (two independent ways, so one working is enough)
def _unwrap(v):
    while isinstance(v, dict) and "type" in v and "data" in v:
        v = v["data"]
    return v


def _walk_devices(o):
    if isinstance(o, dict):
        if "org.bluez.Device1" in o:
            yield o["org.bluez.Device1"]
        for v in o.values():
            yield from _walk_devices(v)
    elif isinstance(o, list):
        for v in o:
            yield from _walk_devices(v)


def _joiner_wire(props):
    """A Mac advertises the service UUID + local name 'wm1<rid>name' (receiver) or 'wm2<rid>' (it has an offer
    for us). Turn that into the same bytes an Android phone sends, so everything downstream is unchanged.
    (An offer's seed isn't in the advert: find_sender_x reads it over GATT.)"""
    uuids = _unwrap(props.get("UUIDs"))
    if not (isinstance(uuids, list) and any(isinstance(u, str) and u.lower() == SVC_UUID for u in uuids)):
        return None
    name = _unwrap(props.get("Name")) or _unwrap(props.get("Alias"))
    if not isinstance(name, str) or len(name) < 11 or not name.startswith("wm"):
        return None
    try:
        rid = bytes.fromhex(name[3:11])
    except ValueError:
        return None
    flag = bytes([P_MAC | F_5G])
    if name[2] == "1":
        return bytes([0x57, T_RX]) + rid + flag + _fit(name[11:].strip() or "Mac", 16)
    if name[2] == "2":
        return bytes([0x57, T_OFFER]) + rid + bytes(6) + flag + b"Mac"
    return None


def parse_objects(doc):
    """{MAC: (rssi, our_data_or_None)} from busctl's JSON of org.bluez GetManagedObjects; None if it has no devices."""
    res, n = {}, 0
    for props in _walk_devices(doc):
        n += 1
        props = _unwrap(props)
        if not isinstance(props, dict):
            continue
        mac = _unwrap(props.get("Address"))
        if not isinstance(mac, str):
            continue
        data = None
        md = _unwrap(props.get("ManufacturerData"))
        if isinstance(md, dict):
            v = _unwrap(md.get(str(MFR_ID)))
            if isinstance(v, list) and all(isinstance(i, int) for i in v):
                data = bytes(v)
        if data is None:
            data = _joiner_wire(props)
        res[mac.upper()] = (_unwrap(props.get("RSSI")), data)
    return res if n else None


def snapshot_busctl():
    if not shutil.which("busctl"):
        return None
    try:
        r = subprocess.run(["busctl", "--system", "--json=short", "call", "org.bluez", "/",
                            "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"],
                           capture_output=True, text=True, timeout=5)
        if r.returncode != 0:
            return None
        return parse_objects(json.loads(r.stdout))
    except Exception:
        return None


def snapshot_info(macs=None, limit=80):
    if macs is None:
        text = ws.btctl("devices", sudo_ok=False, timeout=5)[1]
        macs = list(dict.fromkeys(m.upper() for m in ws.MAC.findall(text)))
    res = {}
    for mac in macs[:limit]:
        t = ws.btctl("info", mac, sudo_ok=False, timeout=4)[1]
        m = re.search(r"RSSI:\s*(-?\d+)", t)
        res[mac] = (int(m.group(1)) if m else None, parse_mfr(t))
    return res


class BleListener:
    """Keeps a Bluetooth LE scan running and reads BlueZ's device list every ~0.6 s.
    A device counts as 'present' once its data or signal strength changes after we started
    listening, so devices BlueZ merely remembers from earlier are not shown."""

    def __init__(self):
        self.proc = None
        self.stop_evt = threading.Event()
        self.lock = threading.Lock()
        self.sig, self.found = {}, {}
        self.last_info = 0.0
        self.paused = False
        self.stats = {"busctl": None, "devices": 0, "ours": 0}

    def _snap(self):
        s = snapshot_busctl()
        self.stats["busctl"] = s is not None
        if s is None:                      # no busctl: ask bluetoothctl (slower, but works)
            return snapshot_info()
        if not any(d for _, d in s.values()) and time.time() - self.last_info > 10:
            # nothing of ours seen: double-check a few nearby devices the other way (cheap: at most 12)
            self.last_info = time.time()
            near = [m for m, (rssi, _) in s.items() if rssi is not None][:12]
            if near:
                merged = dict(s)
                merged.update({k: v for k, v in snapshot_info(near).items() if v[1] is not None})
                return merged
        return s

    heard, _empty_since = None, 0.0
    _HEARD = re.compile(r"\[CHG\]\s+Device\s+([0-9A-F:]{17})\s+(?:RSSI|ManufacturerData)", re.I)

    def _note(self, line):
        m = self._HEARD.search(line)
        if m:
            if self.heard is None:
                self.heard = {}
            self.heard[m.group(1).upper()] = time.time()

    def _rescan_if_empty(self):
        """Nothing listed for a while: restart discovery, which makes BlueZ report every device afresh."""
        now = time.time()
        if self.peers() or not self._empty_since:
            self._empty_since = now
        elif now - self._empty_since > 6:
            self._empty_since = now
            self._write("scan off")
            self._write("scan on")

    def _update(self, snap, baseline=False):
        now = time.time()
        with self.lock:
            self.stats["devices"] = len(snap)
            self.stats["ours"] = sum(1 for _, d in snap.values() if d and wire_decode(d))
            for mac, (rssi, data) in snap.items():
                sig = (rssi, data)
                old = self.sig.get(mac)
                self.sig[mac] = sig
                msg = wire_decode(data) if data else None
                if not msg:
                    self.found.pop(mac, None)
                    continue
                if baseline:
                    seen = 0.0
                elif old is None or old != sig:
                    seen = now
                else:
                    seen = self.found.get(mac, {}).get("seen", 0.0)
                if not baseline:
                    seen = max(seen, (self.heard or {}).get(mac.upper(), 0.0))
                msg.update(mac=mac, seen=seen)
                self.found[mac] = msg

    def start(self):
        if not ws.bt_power_on():
            raise ws.ShareError("Bluetooth is switched off and couldn't be turned on.")
        self.proc = subprocess.Popen(["bluetoothctl"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True, bufsize=1)
        threading.Thread(target=self._log, daemon=True).start()
        try:     # devices BlueZ merely remembers from earlier don't count as present
            self._update(self._snap(), baseline=True)
        except Exception as e:
            ws.dbg(f"baseline scan failed: {e!r}")
        for c in ("set-scan-filter-transport le", "set-scan-filter-duplicate-data on",
                  "menu scan", "transport le", "duplicate-data on", "back", "scan on"):
            try:
                self.proc.stdin.write(c + "\n")
                self.proc.stdin.flush()
            except OSError:
                break
            time.sleep(0.05)
        threading.Thread(target=self._poll, daemon=True).start()

    def _write(self, cmd):
        p = self.proc
        if p:
            try:
                p.stdin.write(cmd + "\n")
                p.stdin.flush()
            except OSError:
                pass

    def pause(self):
        """Scanning off (it competes with Wi-Fi for the radio while files are moving)."""
        self.paused = True
        self._write("scan off")

    def resume(self):
        self.paused = False
        self._write("scan on")

    def _log(self):
        for line in self.proc.stdout:
            line = ws.ANSI.sub("", line).strip()
            self._note(line)
            if re.search(r"fail|error|not ready|discovery|unavailable", line, re.I):
                ws.dbg(f"scan: {line[:140]}")

    def _poll(self):
        while not self.stop_evt.is_set():
            if self.paused:
                self.stop_evt.wait(0.15)
                continue
            try:
                self._update(self._snap())
                self._rescan_if_empty()
            except Exception as e:
                ws.dbg(f"scan poll: {e!r}")
            self.stop_evt.wait(0.15)

    def _fresh(self, mtype, window):
        now = time.time()
        with self.lock:
            return [dict(m) for m in self.found.values()
                    if m["type"] == mtype and m["seen"] > 0 and now - m["seen"] < window]

    def peers(self):
        return self._fresh(T_RX, 15)

    def offers(self, rid):
        return [m for m in self._fresh(T_OFFER, 15) if m["rid"] == rid]

    def stop(self):
        self.stop_evt.set()
        p, self.proc = self.proc, None
        if p:
            try:
                p.stdin.write("scan off\nexit\n")
                p.stdin.flush()
                p.stdin.close()
                p.wait(timeout=4)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass


def bt_discover_x(secs=10, linger=1):
    """Receivers (PCs and phones) nearby. Same return shape as the original bt_discover."""
    if not ws.bt_supported():
        return []
    listener = BleListener()
    listener.start()
    first, end = None, time.time() + secs
    try:
        while time.time() < end:
            time.sleep(0.3)
            if listener.peers() and first is None:
                first = time.time()
            if first and time.time() - first > linger:
                break
        found = listener.peers()
    finally:
        listener.stop()
    ws.dbg(f"scan: {len(found)} receivers; {listener.stats}")
    return [dict(name=m["name"], rid=m["rid"], mac=m["mac"], plat=m["plat"], five=m["five"]) for m in found]


def ble_diag(seconds=8):
    print(f"\nBluetooth LE discovery test ({seconds}s) - keep the other device on Receive:")
    listener = BleListener()
    try:
        listener.start()
        end = time.time() + seconds
        while time.time() < end:
            time.sleep(1)
        peers, st = listener.peers(), listener.stats
        print(f"  read via D-Bus (busctl): {'yes' if st['busctl'] else 'NO (falling back to bluetoothctl info)'}")
        print(f"  Bluetooth devices BlueZ knows: {st['devices']}   with slopDrop data: {st['ours']}")
        for m in peers:
            print(f"  FOUND receiver: {m['name']}  ({ {P_ANDROID: 'phone', P_MAC: 'Mac'}.get(m['plat'], 'computer') }, {m['mac']})")
        if not peers:
            print("  Nothing found. If the device is on Receive, send me the Details log / this output.")
    except ws.ShareError as e:
        print(f"  {e}")
    finally:
        listener.stop()


class BlePresence:
    """Drop-in for the original BtPresence: visible as a receiver and listening for offers.
    Keeps broadcasting for as long as receiving is on."""

    def __init__(self):
        self.adv, self.listener, self.payload = None, None, None
        self.paused = False
        self.stop_evt = threading.Event()

    def start(self, alias):
        name, _, rid = alias.rpartition("|")
        name = ws.clean(name.replace("|", "/"), 40).strip() or "computer"
        if not ws.bt_power_on():
            raise ws.ShareError("Bluetooth is switched off and couldn't be turned on.")
        self.payload = wire_encode(T_RX, rid, None, P_PC, name, my_five())
        self.adv = BleAdvert()
        self.adv.start(self.payload)
        self.listener = BleListener()
        try:
            self.listener.start()
        except Exception:
            self.adv.stop()
            raise
        STATE["listener"], STATE["presence"] = self.listener, self
        threading.Thread(target=self._keep_alive, daemon=True).start()

    def _keep_alive(self):
        while not self.stop_evt.wait(5):
            a = self.adv
            if self.paused or a is None:
                continue
            if a.proc is None or a.proc.poll() is not None:
                ws.dbg("broadcast had stopped - restarting it")
                try:
                    n = BleAdvert()
                    n.start(self.payload)
                    self.adv = n
                except Exception as e:
                    ws.dbg(f"couldn't restart the broadcast: {e!r}")

    def pause(self):
        """Silent radio while the files move over Wi-Fi (the Bluetooth connection to the sender stays up)."""
        self.paused = True
        if self.adv:
            self.adv.stop()
        if self.listener:
            self.listener.pause()

    def resume(self):
        if self.stop_evt.is_set():
            return
        try:
            n = BleAdvert()
            n.start(self.payload)
            self.adv = n
        except Exception as e:
            ws.dbg(f"couldn't resume the broadcast: {e!r}")
        self.paused = False
        if self.listener:
            self.listener.resume()

    def stop(self):
        self.stop_evt.set()
        if STATE.get("presence") is self:
            STATE["listener"] = STATE["presence"] = None
        if self.listener:
            self.listener.stop()
        if self.adv:
            self.adv.stop()
        self.listener = self.adv = None


def _resolve_joiner_offer(m):
    """The Mac's offer is the value of its GATT characteristic. Read it once (about every 5 s while it is
    advertising); the open connection is handed to the session so the Accept answer is instant."""
    now = time.time()
    tried = STATE.setdefault("joiner_tried", {})
    if now - tried.get(m["mac"], 0) < 5:
        return None
    tried[m["mac"]] = now
    g = GattLink(m["mac"])
    try:
        v = g.open(8) and g.read()
    except Exception:
        v = None
    if not v or len(v) < 8 or v[0] != 1:
        g.close()
        return None
    ws.dbg(f"read the offer from {m['mac']} over Bluetooth")
    name = "".join(ch for ch in bytes(v[8:]).decode("utf-8", "ignore") if ch.isprintable()).strip()
    return {"salt": bytes(v[2:8]).hex(), "name": name or "Mac", "five": bool(v[1] & F_5G), "gatt": g}


def find_sender_x(rid, ignored):
    listener = STATE.get("listener")
    if not listener:
        return None
    for m in listener.offers(rid):
        extra = {}
        if m["plat"] in JOINERS:
            if STATE.get("rx_cancel"):
                continue                      # a session is running: don't touch its Bluetooth connection
            r = _resolve_joiner_offer(m)
            if r is None:
                continue
            if r["salt"] in ignored:
                r["gatt"].close()
                continue
            m = dict(m, salt=r["salt"], name=r["name"], five=r["five"])
            extra = {"gatt": r["gatt"]}
        if m["salt"] not in ignored:
            return {"ssid": derive_x(m["salt"], m["plat"], P_PC)["ssid"], "salt": m["salt"], "freq": m.get("freq"),
                    "sender": m["name"] or "Another device", "plat": m["plat"], "mac": m["mac"], **extra}
    return None


# ==========================================================================
# Bluetooth connection (GATT) to an Android phone, through BlueZ over D-Bus (busctl).
# The phone is always the server; the PC is always the client. Messages are tiny (<= 18 bytes):
#   offer  [1][platform flags][seed 6][sender name <= 10 bytes]      (sender -> receiver)
#   answer [0x10] accepted / [0x11] declined                          (receiver -> sender)
# The client writes its message, then polls the characteristic for the other side's.
# ==========================================================================
CHR_UUID = "5a1d0002-7a31-4c1e-9d3e-6a6c6f6e7731"
ACCEPT, DECLINE, CANCEL = 0x10, 0x11, 0x12


class PeerClosed(ws.ShareError):
    """The other device closed the connection cleanly in the middle of a transfer (that is what a cancel looks like)."""


class PeerCancelled(ws.ShareError):
    """The receiver told us it cancelled."""


class Declined(ws.ShareError):
    pass


def offer_bytes(seed, five, name):
    return bytes([1, P_PC | (F_5G if five else 0)]) + bytes.fromhex(seed) + _fit(name, 10)


def _busctl(*args, timeout=10):
    return subprocess.run(["busctl", "--system", *args], capture_output=True, text=True, timeout=timeout)


def _iter_objects(o):
    if isinstance(o, dict):
        if o and all(isinstance(k, str) and k.startswith("/org/bluez") for k in o):
            for k, v in o.items():
                if isinstance(v, dict):
                    yield k, v
            return
        for v in o.values():
            yield from _iter_objects(v)
    elif isinstance(o, list):
        for v in o:
            yield from _iter_objects(v)


def find_characteristic(doc, dev_path):
    for path, ifaces in _iter_objects(doc):
        ch = ifaces.get("org.bluez.GattCharacteristic1")
        if ch is not None and path.startswith(dev_path + "/") and str(_unwrap(ch.get("UUID"))).lower() == CHR_UUID:
            return path
    return None


def find_adapter(doc):
    for path, ifaces in _iter_objects(doc):
        if "org.bluez.Adapter1" in ifaces:
            return path
    return "/org/bluez/hci0"


def parse_ay(text):
    parts = text.split()
    if len(parts) >= 2 and parts[0] == "ay":
        n = int(parts[1])
        return bytes(int(x) for x in parts[2:2 + n])
    return None


class GattLink:
    def __init__(self, mac):
        self.mac, self.dev, self.chr = mac.upper(), None, None

    def _objects(self):
        r = _busctl("--json=short", "call", "org.bluez", "/", "org.freedesktop.DBus.ObjectManager",
                    "GetManagedObjects", timeout=8)
        return json.loads(r.stdout) if r.returncode == 0 else {}

    def open(self, timeout=8):
        if not shutil.which("busctl"):
            return False
        try:
            doc = self._objects()
            self.dev = f"{find_adapter(doc)}/dev_{self.mac.replace(':', '_')}"
            t0 = time.time()
            r = _busctl("call", "org.bluez", self.dev, "org.bluez.Device1", "Connect", timeout=timeout + 6)
            ws.dbg(f"bluetooth connect {self.mac}: exit {r.returncode} in {time.time() - t0:.1f}s "
                   f"{(r.stderr or '').strip()[:80]}")
            end = time.time() + timeout
            while time.time() < end:
                self.chr = find_characteristic(self._objects(), self.dev)
                if self.chr:
                    return True
                time.sleep(0.2)
        except Exception as e:
            ws.dbg(f"bluetooth connect failed: {e!r}")
        return False

    def write(self, data):
        try:
            r = _busctl("call", "org.bluez", self.chr, "org.bluez.GattCharacteristic1", "WriteValue",
                        "aya{sv}", str(len(data)), *[str(b) for b in data], "0", timeout=8)
            if r.returncode != 0:
                ws.dbg(f"bluetooth write failed: {(r.stderr or '').strip()[:100]}")
            return r.returncode == 0
        except Exception as e:
            ws.dbg(f"bluetooth write failed: {e!r}")
            return False

    def read(self):
        try:
            r = _busctl("call", "org.bluez", self.chr, "org.bluez.GattCharacteristic1", "ReadValue", "a{sv}", "0",
                        timeout=6)
            return parse_ay(r.stdout) if r.returncode == 0 else None
        except Exception:
            return None

    def close(self):
        if self.dev:
            try:
                _busctl("call", "org.bluez", self.dev, "org.bluez.Device1", "Disconnect", timeout=5)
            except Exception:
                pass


# ==========================================================================
# WiFi: same TempLink as the original (uses a second virtual WiFi interface when the card allows it,
# so your normal WiFi stays connected), with DHCP-join and 5 GHz options
# ==========================================================================
_SECOND_INTERFACE_FAILED = set()          # adapters that claim a second interface but couldn't start a network on it


class TempLinkX(ws.TempLink):
    host_freq = None

    def host(self, ssid, psk, host_ip, ports=(), want5=False, dhcp_server=False):
        """Start the network beside the normal WiFi if the adapter manages that; otherwise borrow the adapter."""
        caps = self.caps
        adapter = caps.get("iface")
        since = load_cfg().get("no_second_interface", {}).get(adapter, 0)
        if caps.get("mode") == "shared" and (adapter in _SECOND_INTERFACE_FAILED or time.time() - since < 86400):
            self.caps, self.allow_pause = dict(caps, ap=False), True      # don't lose time trying again
        try:
            return self._host(ssid, psk, host_ip, ports, want5, dhcp_server)
        except ws.LinkError as e:
            if getattr(self, "kind", None) != "virtual":
                raise
            ws.dbg(f"second interface failed ({e}); using the whole adapter instead")
            ws.status("Using your WiFi adapter for this transfer. It reconnects afterwards.")
            _SECOND_INTERFACE_FAILED.add(adapter)
            save_cfg({"no_second_interface": {**load_cfg().get("no_second_interface", {}), adapter: time.time()}})
            self.close()                                                  # remove the half-made interface
            self.__init__(dict(caps, ap=False), allow_pause=True)
            return self._host(ssid, psk, host_ip, ports, want5, dhcp_server)

    def _host(self, ssid, psk, host_ip, ports, want5, dhcp_server):
        """dhcp_server: hand out addresses to whoever joins (an Mac can't use a fixed one)."""
        self._prepare("host", ports)
        self._active = True        # starting a network takes the adapter over: close() must reconnect the normal WiFi
        freq = self.caps.get("freq") if self.kind == "virtual" else None
        if freq is None and not want5:
            plans = [("bg", 6)]          # 2.4 GHz works everywhere
        else:
            plans = ws.freq_plans(freq)  # 5 GHz first (faster), 2.4 GHz as the fallback
        used = load_cfg().get("ap_plan")
        if used and tuple(used) in plans:
            plans = [tuple(used)] + [x for x in plans if x != tuple(used)]
        last = None
        for band, channel in plans:
            r = ws.run(["nmcli", "connection", "add", "type", "wifi", "ifname", self.iface,
                        "con-name", self.con, "autoconnect", "no", "ssid", ssid,
                        "802-11-wireless.mode", "ap", "802-11-wireless.band", band,
                        "802-11-wireless.channel", str(channel),
                        "ipv4.method", "shared" if dhcp_server else "manual", "ipv4.addresses", host_ip + "/24",
                        "ipv6.method", "disabled",
                        "wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", psk, "wifi-sec.proto", "rsn",
                        "wifi-sec.pairwise", "ccmp", "wifi-sec.group", "ccmp"])
            if r.returncode == 0:
                r = ws.run(["nmcli", "--wait", "8" if self.kind == "virtual" else "12", "connection", "up", self.con, "ifname", self.iface])
            ws.dbg(f"network on band {band} channel {channel}: exit {r.returncode} {(r.stderr or '').strip()[:100]}")
            if r.returncode == 0:
                if len(plans) > 1:          # a real choice; not "2.4 GHz because the other side has nothing else"
                    save_cfg({"ap_plan": [band, channel]})
                self.host_freq = (2407 if band == "bg" else 5000) + 5 * channel
                return
            ws.run(["nmcli", "connection", "delete", self.con])
            last = r
        raise ws.LinkError("could not start the temporary network: " + (last.stderr or last.stdout).strip())

    _active = False       # has this link taken the WiFi adapter over yet? (one that is only prepared has not)

    def stage(self, ssid, psk, my_ip, ports=(), ap_freq=None, dhcp=False, hidden=False):
        """Everything that does NOT disturb the normal WiFi: decide how to join and create the connection profile.
        This is done while the "accept?" question is still on screen, so activate() has little left to do."""
        self._prepare("join", ports, ap_freq)
        ip = (["ipv4.method", "auto", "ipv4.never-default", "yes", "ipv4.may-fail", "no"] if dhcp else
              ["ipv4.method", "manual", "ipv4.addresses", my_ip + "/24", "ipv4.never-default", "yes"])
        extra = ["802-11-wireless.powersave", "2"]           # 2 = power saving OFF (adds latency, costs speed)
        pin = ssid in _HINTED and channel_of(_HINTED[ssid])
        self._pinned = bool(pin)
        if pin:
            extra += ["802-11-wireless.band", pin[0], "802-11-wireless.channel", str(pin[1])]
        if hidden or pin:                                             # the scan didn't list it: probe for it directly
            extra += ["802-11-wireless.hidden", "yes"]
        # a fixed address is not checked for conflicts first (that takes up to a second; nobody else is on this network)
        quick = [] if dhcp else ["ipv4.dad-timeout", "0"]

        def add(*more):
            return ws.run(["nmcli", "connection", "add", "type", "wifi", "ifname", self.iface, "con-name", self.con,
                           "autoconnect", "no", "ssid", ssid, *ip, *extra, *more, "ipv6.method", "disabled",
                           "wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", psk])
        r = add(*quick)
        if r.returncode != 0 and quick:
            r = add()                                          # an older NetworkManager without that setting
        if r.returncode != 0:
            raise ws.LinkError("could not prepare the connection: " + (r.stderr or r.stdout).strip())

    def close(self):
        if self.kind == "pause" and not self._active:
            self.kind = "unused"                               # never took the WiFi over: nothing to put back
        super().close()

    def join(self, ssid, psk, my_ip, ports=(), timeout=45, ap_freq=None, dhcp=False, cancel=None, hidden=False):
        self.stage(ssid, psk, my_ip, ports, ap_freq, dhcp, hidden)
        self.activate(ssid, timeout, cancel)

    def activate(self, ssid, timeout=45, cancel=None):
        """Switch to the prepared connection (this is the step that takes the adapter off the normal WiFi)."""
        self._active = True
        end, last, refused = time.time() + timeout, None, 0
        while time.time() < end:
            if cancel is not None and cancel.is_set():
                raise Declined()
            last = ws.run(["nmcli", "--wait", "25", "connection", "up", self.con, "ifname", self.iface])
            if last.returncode == 0:
                ws.dbg("joined " + ssid + " on " + str(self.iface))
                return
            ws.dbg(f"joining: {(last.stderr or last.stdout).strip()[:120]}")
            ws.run(["nmcli", "connection", "down", self.con])
            if getattr(self, "_pinned", False):               # that channel didn't work: search them all
                self._pinned = False
                _HINTED.pop(ssid, None)
                ws.run(["nmcli", "connection", "modify", self.con, "802-11-wireless.channel", "0",
                        "802-11-wireless.band", ""])
            ws.run(["nmcli", "device", "wifi", "rescan", "ifname", self.iface, "ssid", ssid])
            time.sleep(1.5)
            refused += "Secrets were required" in (last.stderr + last.stdout)
            if refused >= 3:
                raise ws.LinkError("the network refused the connection")
        raise ws.LinkError("could not join the network: " + ((last.stderr or last.stdout).strip() if last else ""))

    def use_dhcp(self):
        """The fixed address didn't work (the phone uses another subnet): ask the phone for one instead."""
        ws.run(["nmcli", "connection", "modify", self.con, "ipv4.method", "auto", "ipv4.addresses", "",
                "ipv4.may-fail", "no"])
        return ws.run(["nmcli", "connection", "up", self.con, "ifname", self.iface]).returncode == 0


def channel_of(freq):
    """(nmcli band, channel number) for a frequency in MHz, or None."""
    if not freq:
        return None
    if freq == 2484:
        return ("bg", 14)
    if freq < 3000:
        return ("bg", (freq - 2407) // 5)
    if 5000 <= freq < 5950:
        return ("a", (freq - 5000) // 5)
    return None


def host_candidates(iface, default):
    """Where is the other device on the network we just joined? Ask the DHCP lease first."""
    c = []
    g = ws.run(["nmcli", "-g", "IP4.GATEWAY", "device", "show", iface]).stdout.strip().split("\n")[0]
    if re.match(r"^\d+\.\d+\.\d+\.\d+$", g):
        c.append(g)
    dhcp = ws.run(["nmcli", "-g", "DHCP4.OPTION", "device", "show", iface]).stdout
    c += [m.group(1) for m in re.finditer(r"(?:dhcp_server_identifier|routers)\s*=\s*(\d+\.\d+\.\d+\.\d+)", dhcp)]
    c.append(default)
    c = list(dict.fromkeys(c))
    ws.dbg(f"{iface}: other device is probably at {c}; addresses: "
           + " ".join(ws.run(["ip", "-4", "-o", "addr", "show", iface]).stdout.split())[:160])
    return c


# ==========================================================================
# transfer protocol (identical to the Android app), big-endian.
# Who hosts the Wi-Fi network and who sends data are separate things:
#   1. the CLIENT (whoever joined the network) connects and sends int32 len + token
#   2. the HOST answers one byte: 1 = ok, 0 = refused
#   3. the SENDER sends: int32 count; per file int32 len+name, int64 size; then the bytes back to back
#   4. the RECEIVER answers one byte (1) when everything arrived
# ==========================================================================
def _recv_exact(s, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = s.recv(n - len(buf))
        if not chunk:
            raise PeerClosed("The connection closed unexpectedly.")
        buf += chunk
    return bytes(buf)


def _str(text):
    b = text.encode("utf-8")
    return struct.pack(">i", len(b)) + b


def _read_str(s, limit=4096):
    n = struct.unpack(">i", _recv_exact(s, 4))[0]
    if n < 0 or n > limit:
        raise ws.ShareError("Bad data from the other device.")
    return _recv_exact(s, n).decode("utf-8", "replace")


def _safe(name):
    name = os.path.basename(name.replace("\\", "/")).strip()
    return None if name in ("", ".", "..") or "\x00" in name else name


def _server_handshake(c, token):
    try:
        c.settimeout(10)
        ok = hmac.compare_digest(_read_str(c, 256).encode(), token.encode())
    except (OSError, ws.ShareError):
        ok = False
    try:
        c.sendall(b"\x01" if ok else b"\x00")
    except OSError:
        ok = False
    return ok


def _client_handshake(s, token, wait=None):
    s.sendall(_str(token))
    if wait:
        s.settimeout(wait)   # the receiver may still be deciding whether to accept
    answer = _recv_exact(s, 1)
    if answer == b"\x02":   # the host gave up (cancelled) while we were still joining
        raise PeerClosed("The sender cancelled.")
    if answer != b"\x01":
        raise ws.ShareError("The other device refused the connection.")
    s.settimeout(60)


MAX_FILES = 9999      # every receiver (Linux, Android, Mac) accepts this many
TCP_CANCEL = b"\x02"   # receiver -> sender over the Wi-Fi connection: "I cancelled" (the sender's data goes the other way)


def _peer_cancelled(conn):
    """Has the receiver sent its cancel byte (or hung up)? Never blocks."""
    try:
        ready, _, _ = select.select([conn], [], [], 0)
        if not ready:
            return False
        return conn.recv(1) in (TCP_CANCEL, b"")
    except OSError:
        return False


def _drain(sock, secs=2.0):
    """After we send our cancel, read until the other side hangs up, so closing doesn't reset the connection
    (a reset can swallow the cancel byte before the other device reads it)."""
    end = time.time() + secs
    try:
        sock.settimeout(0.5)
        while time.time() < end:
            try:
                if not sock.recv(1 << 16):
                    return
            except socket.timeout:
                continue
    except OSError:
        pass


CHUNK = 1 << 20            # one network/disk block
SMALL_FILE = 256 << 10     # files up to this size are batched


def _send_stream(conn, files, total):
    ws.end_status()
    bar = ws.Bar("Sending", total)
    conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    conn.settimeout(60)
    names = [(n, p, p.stat().st_size) for n, p in files.items()]
    head = struct.pack(">i", len(names))
    for n, _, size in names:
        head += _str(n) + struct.pack(">q", size)
    sent = 0
    pending = bytearray(head)       # small files are packed together: one large write instead of a packet each

    def push(write):
        if _peer_cancelled(conn):
            raise PeerCancelled()
        try:
            return write()
        except OSError:
            if _peer_cancelled(conn):
                raise PeerCancelled()
            raise

    def flush():
        if pending:
            push(lambda: conn.sendall(pending))
            pending.clear()
            bar.update(sent)

    for _, p, size in names:
        with open(p, "rb") as f:
            if size <= SMALL_FILE:
                data = f.read(size)
                if len(data) != size:
                    raise ws.ShareError(f"{p.name} changed while sending.")
                pending += data
                sent += size
                if len(pending) >= CHUNK:
                    flush()
                continue
            flush()
            pos = 0
            while pos < size:
                n = push(lambda: conn.sendfile(f, offset=pos, count=min(4 * CHUNK, size - pos)))
                if not n:
                    raise ws.ShareError(f"{p.name} changed while sending.")
                pos += n
                sent += n
                bar.update(sent)
    flush()
    answer = b""
    try:
        conn.settimeout(60)         # the receiver may still be writing the last buffers to a slow disk
        answer = conn.recv(1)       # the receiver's "got it" (or its cancel)
    except OSError:
        pass
    if answer == TCP_CANCEL:
        raise PeerCancelled()
    if answer != b"\x01":
        raise ws.ShareError("Everything was sent, but the other device didn't confirm it saved the files. "
                            "Check there before deleting anything.")
    return bar.finish()


def _recv_stream(sock, dest, pre=None):
    """pre: the session's state dict; pre["user_cancelled"] is set when the person pressed Cancel here."""
    def mine():
        return pre is not None and pre.get("user_cancelled")

    sock.settimeout(30)
    n = struct.unpack(">i", _recv_exact(sock, 4))[0]
    if not 0 <= n <= 10000:
        raise ws.ShareError("The sender sent a bad file list.")
    listing = []
    for _ in range(n):
        name = _read_str(sock)
        size = struct.unpack(">q", _recv_exact(sock, 8))[0]
        if size < 0:
            raise ws.ShareError("The sender sent a bad file list.")
        listing.append({"name": name, "size": size})
    dest.mkdir(parents=True, exist_ok=True)
    total = sum(f["size"] for f in listing)
    ws.end_status()
    bar, got = ws.Bar("Receiving", total), 0
    buf = memoryview(bytearray(CHUNK))      # reused for every read: no new allocation per block
    for f in listing:
        target = ws.unique_path(dest, ws.safe_rel(f["name"]) or "file")
        part = target.with_name(target.name + ".part")
        try:
            with open(part, "wb") as out:
                left = f["size"]
                while left > 0:
                    count = sock.recv_into(buf, min(CHUNK, left))
                    if mine():
                        _drain(sock)
                        raise ws.Cancelled()
                    if not count:
                        raise PeerClosed("A file arrived incomplete.")
                    out.write(buf[:count])
                    left -= count
                    got += count
                    bar.update(got)
            part.rename(target)
        except BaseException:
            part.unlink(missing_ok=True)
            raise
    summary = bar.finish()
    sock.sendall(b"\x01")
    # Don't close (or let the caller take the Wi-Fi down) until the sender has read the ack: dropping the network right
    # after the write can lose it, and the sender then waits for it (stuck at 99%).
    try:
        sock.shutdown(socket.SHUT_WR)
    except OSError:
        pass
    _drain(sock, 2.0)
    return summary, listing


def accept_client(link, peer_name, cancel=None, exc=None):
    """We host the network: wait for the other device to connect and pass the handshake. Returns the socket."""
    srv = None
    for _ in range(20):
        s = socket.socket()
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("0.0.0.0", link["port"]))
            s.listen(2)
            srv = s
            break
        except OSError:
            s.close()
            time.sleep(0.3)
    if not srv:
        raise ws.ShareError("Couldn't start the file server.")
    conn = None
    try:
        srv.settimeout(1.0)
        start = time.time()
        while conn is None:
            if cancel is not None and cancel.is_set():
                raise (exc or ws.Cancelled)()
            if time.time() - start > ws.ACCEPT_TIMEOUT:
                raise ws.ShareError(f"{peer_name} didn't connect. It may have declined, or its WiFi couldn't "
                                    "join this computer's network - try again with the devices closer together.")
            try:
                c, _ = srv.accept()
            except socket.timeout:
                continue
            if _server_handshake(c, link["token"]):
                conn = c
            else:
                c.close()
    finally:
        srv.close()
    return conn


def serve_files(link, files, total, peer_name, cancel=None, on_connect=None):
    """We host the network AND send (PC -> PC, PC -> Mac)."""
    conn = accept_client(link, peer_name, cancel, Declined)
    if on_connect:
        on_connect()
    try:
        return _send_stream(conn, files, total)
    finally:
        conn.close()


def tcp_connect(hosts, port, timeout=30, cancel=None, pace=(0.4, 2.0)):
    """pace = (pause between rounds, how long one attempt may take)."""
    hosts = [hosts] if isinstance(hosts, str) else hosts
    end = time.time() + timeout
    while time.time() < end:
        if cancel is not None and cancel.is_set():
            raise Declined()
        for h in hosts:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                s.settimeout(pace[1])
                s.connect((h, port))
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                s.settimeout(30)
                ws.dbg(f"connected to {h}:{port}")
                return s
            except OSError:
                s.close()
        time.sleep(pace[0])
    raise ws.ShareError(f"Joined the network but couldn't reach the other device (tried {', '.join(hosts)} port {port}). "
                        "See Details for the network addresses.")


def receive_files(sock, token, dest, pre=None):
    _client_handshake(sock, token)
    return _recv_stream(sock, dest, pre)


# ==========================================================================
# finding the other device's network and joining it WITHOUT slowing it down
# ==========================================================================
def _scan_for(iface, ssid):
    """[(name, MHz)] like ws.wifi_scan, but asks for this one network BY NAME (a directed scan): much quicker than
    listening for every network on every channel. Where NetworkManager doesn't know that option, the ordinary scan runs."""
    r = ws.run(["nmcli", "device", "wifi", "rescan", "ifname", iface, "ssid", ssid])
    said = ((r.stderr or "") + (r.stdout or "")).lower()
    if r.returncode != 0 and "not allowed" not in said and "immediately" not in said:
        ws.run(["nmcli", "device", "wifi", "rescan", "ifname", iface])
    text = ws.run(["nmcli", "-t", "-f", "SSID,FREQ", "device", "wifi", "list", "ifname", iface,
                   "--rescan", "no"]).stdout      # read what the directed scan found; never wait for a full one
    found = []
    for line in text.splitlines():
        name, _, freq = line.rpartition(":")
        m = re.match(r"\s*(\d+)", freq)
        found.append((ws.nm_unescape(name), int(m.group(1)) if m else None))
    return found


def find_network(ssid, timeout, cancel=None):
    """Look for the other device's network; returns its frequency (MHz), or None if the scan never listed it.
    None is not an error: joining then probes for the network directly (see join_fast)."""
    began = time.time()
    end = began + timeout
    while time.time() < end:
        if cancel is not None and cancel.is_set():
            raise Declined()
        for iface, _ in ws.wifi_devices():
            for name, freq in _scan_for(iface, ssid):
                if name == ssid:
                    ws.dbg(f"timing: network {ssid} seen on {freq} MHz after {time.time() - began:.1f}s")
                    return freq
        time.sleep(0.2)
    ws.dbg(f"network {ssid} not in the scan list after {timeout:.0f}s - will join by probing for it")
    return None


_PRIV = {}


def can_virtual():
    """A second virtual WiFi interface needs administrator rights. Only count on it when they are free
    (running as root, or sudo without a password) - otherwise the window would stop and ask for a password
    in the middle of every transfer, which is slower than pausing the WiFi for a few seconds."""
    if "ok" not in _PRIV:
        ok = os.geteuid() == 0 or bool(load_cfg().get("allow_wifi_prompt")) or ws.admin.installed()
        if not ok and shutil.which("sudo"):
            try:
                ok = ws.run(["sudo", "-n", "true"]).returncode == 0
            except Exception:
                ok = False
        _PRIV["ok"] = ok
    return _PRIV["ok"]


def needs_pause(c, freq):
    """Must our normal WiFi be paused to join this network at full speed?"""
    if c["mode"] != "shared":
        return False                                      # an idle second adapter: nothing to pause
    if not freq or (c["freq"] and c["freq"] != freq):
        return True                                       # different/unknown channel: the radio would time-slice
    return not can_virtual()                              # same channel, but a second interface would need a password


def link_report(iface, scan_freq=None):
    """Log the channel and bitrate we actually got; returns e.g. ' over 5 GHz' for the Done message."""
    f = scan_freq
    try:
        out = ws.run(["iw", "dev", iface, "link"]).stdout if shutil.which("iw") else ""
        m = re.search(r"freq:\s*(\d+)", out)
        if m:
            f = int(m.group(1))
        rates = " ".join(re.findall(r"(?:tx|rx) bitrate:[^\n]*", out))
        ws.dbg(f"link {iface}: {f} MHz {rates}")
    except Exception:
        pass
    return "" if not f else (" over 5 GHz" if f >= 5000 else " over 2.4 GHz")


def join_fast(caps, ssid, psk, join_ip, dhcp, freq, cancel=None, timeout=45, stage_only=False):
    """Join the other device's network at full speed.
    Same channel + free admin rights (or a second adapter): a second virtual interface, WiFi stays connected.
    Otherwise the normal WiFi is paused for the transfer and restored afterwards (fast, no password)."""
    c = ws.norm_caps(caps)
    differs = needs_pause(c, freq)
    use = dict(c)
    if differs:
        use["sta"] = False            # makes TempLink pause the home WiFi instead of sharing the radio
    t0 = time.time()
    tmp = TempLinkX(use, allow_pause=True)
    ws.dbg(f"join: mode={c['mode']} home channel={c['freq']} target={freq} pause-home-wifi={differs}")
    if stage_only:                    # prepare only; finish_join() switches over once the person has said yes
        tmp.stage(ssid, psk, join_ip, dhcp=dhcp, ap_freq=freq, hidden=not freq)
        ws.dbg(f"timing: connection prepared in {time.time() - t0:.1f}s (WiFi not touched yet)")
        return tmp
    tmp.join(ssid, psk, join_ip, dhcp=dhcp, ap_freq=freq, cancel=cancel, timeout=timeout, hidden=not freq)
    ws.dbg(f"timing: joined in {time.time() - t0:.1f}s")
    tmp.band = link_report(tmp.iface, freq)
    return tmp


def finish_join(tmp, ssid, freq, cancel=None, timeout=45):
    """The second half of join_fast(stage_only=True)."""
    t0 = time.time()
    tmp.activate(ssid, timeout=timeout, cancel=cancel)
    ws.dbg(f"timing: joined in {time.time() - t0:.1f}s")
    tmp.band = link_report(tmp.iface, freq)
    return tmp


def reach(tmp, info, cancel=None, timeout=30):
    """TCP connection to the other device. With a fixed address we connect at once (no DHCP wait); if that
    doesn't work (a phone with another subnet) we fall back to asking for an address."""
    t0 = time.time()
    if info.get("static"):
        try:   # no lookups first (each is a program to start): knock on the usual door at once, and keep knocking fast
            s = tcp_connect([info["host_ip"]], info["port"], timeout=2.5, cancel=cancel, pace=(0.1, 1.0))
            ws.dbg(f"timing: connected in {time.time() - t0:.1f}s")
            return s
        except ws.ShareError as e:
            ws.dbg(f"fixed address didn't work ({e}); asking the phone for an address instead")
            _STATIC["bad"] = True                  # this phone doesn't use the usual range: ask from now on
            tmp.use_dhcp()
    hosts = host_candidates(tmp.iface, info["host_ip"])
    s = tcp_connect(hosts, info["port"], timeout=timeout, cancel=cancel)
    ws.dbg(f"timing: connected in {time.time() - t0:.1f}s")
    return s


def bt_quiet(g):
    """Data is about to flow over WiFi: hang up Bluetooth so it can't compete for the radio
    (PC<->PC has no Bluetooth link during a transfer and is fast; this makes phone<->PC the same).
    A cancel from here on travels over the WiFi connection itself, which closes instantly.
    Set "bt_during_transfer": true in ~/.config/slopdrop/config.json to keep the link instead."""
    if g is not None and not load_cfg().get("bt_during_transfer"):
        ws.dbg("bluetooth disconnected so the transfer gets the whole radio")
        threading.Thread(target=g.close, daemon=True).start()


def _answer(hit, accepted):
    """Tell the sender over Bluetooth that we accepted/declined (best effort, phones only)."""
    if hit.get("plat") not in (P_ANDROID,) + JOINERS or not hit.get("mac"):
        return
    g = GattLink(hit["mac"])
    try:
        if g.open(6):
            g.write(bytes([ACCEPT if accepted else DECLINE]))
            ws.dbg("answer sent over Bluetooth")
    finally:
        g.close()


# ==========================================================================
# receiver / sender sessions (replace the originals)
# ==========================================================================
def _answer_open(pre, hit, accepted):
    """Send Accept/Decline over the Bluetooth connection that was opened when the offer arrived."""
    g = pre.get("bt")
    if g is not None and pre.get("bt_ok") and g.write(bytes([ACCEPT if accepted else DECLINE])):
        ws.dbg("answer sent over the open Bluetooth connection")
        return
    if hit.get("plat") in (P_ANDROID,) + JOINERS and hit.get("mac"):
        _answer(hit, accepted)   # fallback: open a new connection just for the answer


def _receive_session(hit, recv_dir):
    info = derive_x(hit["salt"], hit["plat"], P_PC)
    caps = ws.local_caps()
    c = ws.norm_caps(caps)
    pre = {"bt": None, "bt_ok": False, "freq": None, "err": None, "cancelled": False,
           "user_cancelled": False, "cancel": threading.Event()}
    over = threading.Event()          # set when this session ends
    quiet = threading.Event()         # set once data flows: no more Bluetooth polling
    presence = STATE.get("presence")
    paused = False
    answer_t = pause_t = None
    t_accept = connected_after = None
    sock_holder = {}
    phone = hit.get("plat") in (P_ANDROID,) + JOINERS and hit.get("mac")
    joiner = hit.get("plat") in JOINERS        # a Mac can only join: THIS computer creates the network

    def open_bt():
        # connect to the phone NOW, while the Accept question is up, so the answer is instant
        if phone:
            g = hit.get("gatt") or GattLink(hit["mac"])   # an Mac's connection is already open (offer was read)
            pre["bt"] = g
            pre["bt_ok"] = True if hit.get("gatt") else g.open(10)
            ws.dbg(f"bluetooth connection to {hit['sender']} open: {pre['bt_ok']}")

    def scan_net():
        # find the phone's network channel now, so joining after Accept is immediate
        if joiner:
            return
        try:
            if hit.get("freq"):
                _HINTED[info["ssid"]] = pre["freq"] = hit["freq"]     # already up: no search needed
            else:
                pre["freq"] = find_network(info["ssid"], 10, pre["cancel"])
        except Exception as e:
            pre["err"] = e
            return
        # If joining can't disturb anything (an idle second adapter, or the same channel with admin rights already
        # given) do it NOW, while the question is on screen: the seconds it takes then pass while the person decides,
        # not after the click. If it would pause the home WiFi it waits for the answer, as before.
        if pre["freq"] and not needs_pause(c, pre["freq"]) and not pre["cancel"].is_set():
            try:
                pre["tmp"] = join_fast(caps, info["ssid"], info["psk"], info["join_ip"], info["dhcp"], pre["freq"],
                                       cancel=pre["cancel"])
                ws.dbg("joined early, while the question was showing")
            except Exception as e:
                ws.dbg(f"early join didn't work ({e!r}); joining after Accept instead")
        elif not pre["cancel"].is_set():
            # Joining would take the normal WiFi off, so that waits for the answer. But PREPARING the connection
            # disturbs nothing: do it now, so the click only has to switch over.
            try:
                pre["staged"] = join_fast(caps, info["ssid"], info["psk"], info["join_ip"], info["dhcp"], pre["freq"],
                                          cancel=pre["cancel"], stage_only=True)
            except Exception as e:
                ws.dbg(f"couldn't prepare the connection early ({e!r}); doing it after Accept")

    def on_sender_cancel():
        if pre["cancelled"]:
            return
        pre["cancelled"] = True
        ws.dbg("the sender cancelled")
        pre["cancel"].set()
        s_ = sock_holder.get("sock")
        if s_ is not None:
            try:
                s_.close()
            except OSError:
                pass
        dismiss = ws.HOOKS.get("dismiss")
        if dismiss:
            dismiss()     # close the Accept question if it is still showing

    def user_cancel():
        """The person pressed Cancel on this computer: stop, and make sure the sender is told."""
        if pre["user_cancelled"] or pre["cancelled"]:
            return
        pre["user_cancelled"] = True
        ws.dbg("cancelled here - telling the sender")
        pre["cancel"].set()
        s_ = sock_holder.get("sock")
        if s_ is not None:                      # files are moving: tell it over the Wi-Fi connection
            try:
                s_.sendall(TCP_CANCEL)
                s_.shutdown(socket.SHUT_WR)
            except OSError:
                pass
        else:                                   # still connecting: Bluetooth is the only way to reach a phone
            g_ = pre.get("bt")
            if g_ is not None and pre.get("bt_ok"):
                pre["cancel_writer"] = threading.Thread(target=lambda: g_.write(bytes([CANCEL])), daemon=True)
                pre["cancel_writer"].start()

    STATE["rx_cancel"] = user_cancel

    bt_t = threading.Thread(target=open_bt, daemon=True)
    scan_t = threading.Thread(target=scan_net, daemon=True)

    def watch_cancel():
        bt_t.join(12)
        g = pre["bt"]
        if g is None or not pre["bt_ok"]:
            return
        while not over.is_set() and not quiet.is_set():
            v = g.read()
            if v and v[0] == CANCEL:
                on_sender_cancel()
                return
            over.wait(0.3)

    bt_t.start()
    scan_t.start()
    threading.Thread(target=watch_cancel, daemon=True).start()
    ws.dbg(f"offer from {hit['sender']} shown")
    print()
    try:
        note = (" (Your WiFi may disconnect briefly if it is on a different channel.)"
                if c["mode"] == "shared" else "")
        if joiner:
            note = (" (This computer will create a temporary WiFi network for the Mac"
                    + (" and your own WiFi will disconnect until it's done." if ws.host_plan(caps) else ".") + ")")
        accepted = ws.confirm(f"{hit['sender']} wants to send you files.{note} Accept?", default=False)
        if pre["cancelled"]:
            ws.out("The sender cancelled.")
            return "failed"
        # Tell the sender in the background: it learns of the connection from the connection itself, so the answer
        # (a Bluetooth write) must not hold up the join. A "no" is still sent before we go.
        answer_t = threading.Thread(target=lambda: (bt_t.join(12), _answer_open(pre, hit, accepted)), daemon=True)
        answer_t.start()
        if not accepted:
            answer_t.join(15)
            pre["cancel"].set()
            ws.out("Declined.")
            return "declined"
        t_accept = time.time()
        ws.status("Receiving  connecting...")
        if presence:
            paused = True         # silent radio so Wi-Fi gets all of it; done alongside the join, not before it
            pause_t = threading.Thread(target=presence.pause, daemon=True)
            pause_t.start()
        scan_t.join(50)           # normally it has found the network already; an early join is part of it
        if isinstance(pre["err"], (Declined, ws.Cancelled)):
            raise pre["err"]
        if pre["err"]:
            ws.dbg(f"scan problem: {pre['err']!r} - joining anyway")
        if joiner:
            ws.status("Receiving  setting up the WiFi connection...")
            tmp = TempLinkX(caps, allow_pause=ws.host_plan(caps))
            try:
                tmp.host(info["ssid"], info["psk"], info["host_ip"], ports=[info["port"]], want5=True,
                         dhcp_server=True)
                ws.status(f"Receiving  waiting for {hit['sender']} to connect...")
                sock = accept_client(info, hit["sender"], pre["cancel"])
                sock_holder["sock"] = sock
                quiet.set()
                bt_quiet(pre.get("bt"))
                try:
                    summary, listing = _recv_stream(sock, recv_dir, pre)
                finally:
                    sock.close()
            finally:
                tmp.close()
        else:
            tmp = pre.pop("tmp", None)        # joined while the question was showing: nothing left to wait for
            if tmp is None:
                staged = pre.pop("staged", None)   # prepared while it was showing: only the switch-over is left
                if staged is not None:
                    try:
                        tmp = finish_join(staged, info["ssid"], pre["freq"], cancel=pre["cancel"])
                    except (Declined, ws.Cancelled):
                        staged.close()
                        raise
                    except Exception as e:
                        staged.close()
                        ws.dbg(f"switching over failed ({e!r}); joining from scratch")
                if tmp is None:
                    tmp = join_fast(caps, info["ssid"], info["psk"], info["join_ip"], info["dhcp"], pre["freq"],
                                    cancel=pre["cancel"])
            try:
                ws.status(f"Receiving  connected - contacting {hit['sender']}...")
                with reach(tmp, info, pre["cancel"]) as sock:
                    sock_holder["sock"] = sock
                    connected_after = time.time() - t_accept
                    ws.dbg(f"timing: Accept -> connected to the sender in {connected_after:.1f}s")
                    quiet.set()      # from here the TCP connection itself tells us if the sender cancels
                    bt_quiet(pre.get("bt"))
                    summary, listing = receive_files(sock, info["token"], recv_dir, pre)
            finally:
                tmp.close()
        took = f" (connected {connected_after:.1f}s after Accept)" if connected_after is not None else ""
        ws.out(f"Done. {summary}{getattr(tmp, 'band', '')}{took}\nSaved in {recv_dir}")
        if ws.HOOKS.get("received"):
            ws.HOOKS["received"](str(recv_dir), listing)
        return "ok"
    except (ws.Cancelled, Declined, ws.ShareError, OSError, struct.error) as e:
        ws.end_status()
        if pre["user_cancelled"]:
            ws.out("Cancelled.")
        elif pre["cancelled"] or isinstance(e, PeerClosed):
            ws.out("The sender cancelled.")
        elif isinstance(e, (ws.Cancelled, Declined)):
            ws.out("Cancelled.")
        elif isinstance(e, (ConnectionError, socket.timeout)):
            ws.out("Failed: the Wi-Fi connection to the sender was lost.")   # not the OS text ("Software caused connection abort")
        else:
            ws.out(f"Failed: {e}")
        return "failed"
    except Exception as e:                       # a bug must show up on screen, not vanish
        ws.dbg(f"unexpected error: {e!r}")
        ws.end_status()
        ws.out(f"Failed: unexpected error ({e!r}). See Details.")
        return "failed"
    finally:
        over.set()
        pre["cancel"].set()
        STATE["rx_cancel"] = None
        _CAPS["t"] = 0.0
        scan_t.join(20)                         # an early join still running stops once `cancel` is set
        for key in ("tmp", "staged"):           # joined or prepared early but never used (declined, cancelled, failed)
            leftover = pre.pop(key, None)
            if leftover is not None:
                try:
                    leftover.close()
                except Exception as e:
                    ws.dbg(f"closing the early connection: {e!r}")
        if pause_t is not None:
            pause_t.join(10)                    # never resume while the pause is still being done
        if paused and presence:
            presence.resume()
        if answer_t is not None:
            answer_t.join(5)
        if pre.get("cancel_writer"):
            pre["cancel_writer"].join(5)
        if pre.get("bt"):
            pre["bt"].close()


def cancel_receive_x():
    """Called by the window's Cancel button while a transfer is being received. True if there was one."""
    fn = STATE.get("rx_cancel")
    if fn:
        fn()
        return True
    return False


def receive_session_x(hit, recv_dir):
    """Never let an error vanish: whatever goes wrong shows up on screen and in Details."""
    try:
        return _receive_session(hit, recv_dir)
    except Exception as e:
        ws.dbg(f"unexpected error: {e!r}")
        ws.end_status()
        ws.out(f"Failed: unexpected error ({e!r}). See Details.")
        return "failed"


def _uninterrupted(fn):
    """Run fn to completion even if Cancel (a KeyboardInterrupt raised into this thread) arrives meanwhile."""
    finished = threading.Event()

    def run():
        try:
            fn()
        finally:
            finished.set()

    threading.Thread(target=run).start()
    while True:
        try:
            while not finished.is_set():
                time.sleep(0.05)    # not Thread.join: interrupting it makes CPython think the thread has ended
            return
        except KeyboardInterrupt:
            ws.dbg("cancel pressed while cleaning up - finishing the cleanup first")


def do_send_x(peer, files, name, total):
    if not files:
        raise ws.ShareError("Those files aren't there any more.")
    if len(files) > MAX_FILES:
        raise ws.ShareError(f"That's {len(files)} files; at most {MAX_FILES} can go at once. Zip the folder first.")
    from .warm import WARM
    warm = WARM.take(peer)             # first: for a phone this releases the adapter before anything looks at it
    tmp = adv = None
    stop, done = threading.Event(), threading.Event()
    decided, accepted_evt = threading.Event(), threading.Event()
    connected = threading.Event()      # Wi-Fi connection made: Bluetooth is no longer needed
    holder, completed = {}, False
    who = re.sub(r" \(phone\)$", "", peer["name"])
    t_start = time.time()
    marks = {}

    def mark(what):
        marks[what] = time.time() - t_start
        ws.dbg(f"timing: {what} at {marks[what]:.1f}s")

    pre_bt = None
    if peer.get("plat") in (P_ANDROID,) + JOINERS and peer.get("mac"):
        pre_bt = {"g": GattLink(peer["mac"]), "ok": False, "done": threading.Event()}

        def pre_open():
            try:
                pre_bt["ok"] = pre_bt["g"].open(8)
            except Exception as e:
                ws.dbg(f"bluetooth pre-connect: {e!r}")
            finally:
                pre_bt["done"].set()
                if pre_bt["ok"]:
                    mark("bluetooth connected")

        threading.Thread(target=pre_open, daemon=True).start()
    try:
        caps = ws.local_caps()
        c = ws.norm_caps(caps)
        link = new_link_x(peer.get("plat", P_PC))
        seed, five = link["salt"], my_five()
        offer = offer_bytes(seed, five, name)
        ws.dbg(f"offer to {peer['name']}: {link['ssid']} host={link['host']} 5GHz-radio={five}")

        def talk():
            try:
                talk_inner()
            except Exception as e:
                ws.dbg(f"bluetooth helper: {e!r}")
            finally:
                decided.set()

        def talk_inner():
            if pre_bt is not None:                  # the connection was started when the send began
                pre_bt["done"].wait(14)
                g, opened = pre_bt["g"], pre_bt["ok"]
            else:
                g = GattLink(peer["mac"]) if peer.get("mac") else None
                opened = bool(g) and g.open(8)
            if g and opened and g.write(offer):
                holder["gatt"] = g
                decided.set()
                mark("offer delivered over Bluetooth")
                ws.status(f"Sending  waiting for {peer['name']} to accept...")
                end = time.time() + ws.ACCEPT_TIMEOUT
                # keep listening after the Accept until the Wi-Fi connection exists: the receiver can still cancel
                while time.time() < end and not done.is_set() and not connected.is_set():
                    v = g.read()
                    if v and v[0] == ACCEPT and not accepted_evt.is_set():
                        mark("accepted")
                        accepted_evt.set()
                        ws.status(f"Sending  {peer['name']} accepted - connecting...")
                        end = time.time() + 120
                    if v and v[0] == DECLINE:
                        stop.set()
                        return
                    if v and v[0] == CANCEL:
                        ws.dbg("the receiver cancelled")
                        holder["peer_cancel"] = True
                        stop.set()
                        return
                    time.sleep(0.3 if accepted_evt.is_set() else 0.06)
            elif peer.get("plat") in JOINERS:
                holder["bt_failed"] = True
                stop.set()
            else:
                ws.dbg("Bluetooth connection failed - announcing instead")
                ws.status(f"Sending  waiting for {peer['name']} to accept...")
                a = BleAdvert()
                holder["adv"] = a
                a.start(wire_encode(T_OFFER, peer["rid"], seed, P_PC, name, five))


        if link["host"] == "receiver":
            # ---- PC -> phone: the phone creates the network; we tell it over Bluetooth and join it
            ws.status(f"Sending  contacting {peer['name']}...")
            threading.Thread(target=talk, daemon=True).start()
            freq = find_network(link["ssid"], 8, stop)
            staged = False
            if needs_pause(c, freq):
                # Joining now would take this computer's WiFi offline, so that waits until the receiver has accepted.
                # PREPARING the connection disturbs nothing, so it is done now and only the switch-over is left.
                try:
                    tmp = join_fast(caps, link["ssid"], link["psk"], link["join_ip"], link["dhcp"], freq,
                                    cancel=stop, timeout=60, stage_only=True)
                    staged = True
                except Exception as e:
                    ws.dbg(f"couldn't prepare the connection early ({e!r}); doing it after the answer")
                decided.wait(15)
                if holder.get("gatt"):
                    ws.status(f"Sending  waiting for {peer['name']} to accept...")
                    deadline = time.time() + ws.ACCEPT_TIMEOUT
                    while not (accepted_evt.is_set() or stop.is_set()) and time.time() < deadline:
                        time.sleep(0.1)
                    if stop.is_set():
                        raise Declined()
                    if not accepted_evt.is_set():
                        raise ws.ShareError(f"{who} didn't answer.")
            if staged:
                try:
                    tmp = finish_join(tmp, link["ssid"], freq, cancel=stop, timeout=60)
                except (Declined, ws.Cancelled):
                    raise
                except Exception as e:
                    ws.dbg(f"switching over failed ({e!r}); joining from scratch")
                    tmp.close()
                    tmp = None
            if tmp is None or not staged:
                tmp = join_fast(caps, link["ssid"], link["psk"], link["join_ip"], link["dhcp"], freq, cancel=stop,
                                timeout=60)
            ws.status(f"Sending  connected - contacting {peer['name']}...")
            with reach(tmp, link, stop, timeout=ws.ACCEPT_TIMEOUT) as sock:
                _client_handshake(sock, link["token"], wait=ws.ACCEPT_TIMEOUT)
                connected.set()
                bt_quiet(holder.get("gatt"))
                mark("sending")
                summary = _send_stream(sock, files, total)
        elif peer.get("plat") in JOINERS:
            # ---- PC -> Mac: an Mac can only JOIN, so we create the network (with DHCP). The offer goes to the
            #      Mac over Bluetooth (we connect to it); its answer and a cancel come back the same way.
            pause = ws.host_plan(caps)
            what = ("Your WiFi hotspot will be switched off while sending (and back on afterwards)"
                    if c["base_type"] == "AP" else "This computer's WiFi will disconnect until the transfer finishes")
            if pause and not ws.confirm(f"\n{what}. Continue?", default=False):
                raise ws.Cancelled()
            ws.status(f"Sending  contacting {peer['name']}...")
            threading.Thread(target=talk, daemon=True).start()
            tmp = TempLinkX(caps, allow_pause=pause)
            tmp.host(link["ssid"], link["psk"], link["host_ip"], ports=[link["port"]], want5=True, dhcp_server=True)
            ws.status(f"Sending  waiting for {peer['name']} to accept...")

            def on_connect():
                connected.set()
                bt_quiet(holder.get("gatt"))
                mark("sending")

            summary = serve_files(link, files, total, peer["name"], cancel=stop, on_connect=on_connect)
        else:
            # ---- PC -> PC: we create the network (same as the original program: same channel as our WiFi
            #      when possible, 5 GHz otherwise) and announce it with a Bluetooth broadcast
            freq = None
            if warm:
                seed, link = warm["seed"], warm["link"]          # known at once, even while still starting
                freq = getattr(warm.get("tmp"), "host_freq", None)
            pause = not warm and ws.host_plan(caps)
            what = ("Your WiFi hotspot will be switched off while sending (and back on afterwards)"
                    if c["base_type"] == "AP" else "This computer's WiFi will disconnect until the transfer finishes")
            if pause and not ws.confirm(f"\n{what}. Continue?", default=False):
                raise ws.Cancelled()
            ws.status("Sending  setting up the WiFi connection...")
            adv, err = BleAdvert(), []

            def announce():
                try:
                    adv.start(wire_encode(T_OFFER, peer["rid"], seed, P_PC, name, five, freq))
                except Exception as e:
                    err.append(e)

            th = threading.Thread(target=announce, daemon=True)
            th.start()
            if warm:
                tmp = WARM.wait(warm, peer)
                if not tmp:
                    caps = ws.local_caps()
                    pause = ws.host_plan(caps)
            if not tmp:
                tmp = TempLinkX(caps, allow_pause=pause)
                tmp.host(link["ssid"], link["psk"], link["host_ip"], ports=[link["port"]],
                         want5=five and peer.get("five", False))
            th.join(8)
            if err:
                raise err[0]
            ws.status(f"Sending  waiting for {peer['name']} to accept...")
            summary = serve_files(link, files, total, peer["name"], on_connect=lambda: mark("sending"))
        completed = True
        ready = marks.get("sending")
        acc = marks.get("accepted")
        setup = ""
        if ready is not None:
            setup = f"  |  ready in {ready:.1f}s" + (f" ({ready - acc:.1f}s after Accept)" if acc is not None else "")
        ws.out(f"Done. {summary}{getattr(tmp, 'band', '')}{setup}")
    except PeerCancelled:
        ws.end_status()
        ws.out(f"Cancelled by {who}.")
    except Declined:
        ws.end_status()
        if holder.get("peer_cancel"):
            ws.out(f"Cancelled by {who}.")
        elif holder.get("bt_failed"):
            raise ws.ShareError(f"Couldn't reach {who} over Bluetooth. Keep it on the Receive screen, close by.")
        else:
            raise ws.ShareError(f"{peer['name']} declined the transfer.")
    except (ws.Cancelled, KeyboardInterrupt):
        ws.end_status()
        ws.out(f"Cancelled by {who}." if holder.get("peer_cancel") else "Cancelled.")
    except (OSError, struct.error) as e:
        ws.end_status()
        raise ws.ShareError(f"The transfer failed: {e}")
    except (ws.ShareError, ws.Cancelled):
        raise
    except Exception as e:
        ws.dbg(f"unexpected error: {e!r}")
        ws.end_status()
        raise ws.ShareError(f"Unexpected error ({e!r}). See Details.")
    finally:
        done.set()

        def cleanup():
            gatt = holder.get("gatt")
            advert = adv or holder.get("adv")
            steps = []
            if gatt and not completed:
                steps.append(lambda: gatt.write(bytes([CANCEL])))     # tell the phone right away
            if advert:
                steps.append(advert.stop)
            if gatt:
                steps.append(gatt.close)
            elif pre_bt is not None and pre_bt["ok"]:
                steps.append(pre_bt["g"].close)                      # connected early but never used
            if tmp:
                steps.append(tmp.close)                              # this gives the normal Wi-Fi back
            steps.append(lambda: ws.bt_forget(peer.get("mac")))
            for step in steps:
                try:
                    step()
                except Exception as e:                               # one failing step must not skip the rest
                    ws.dbg(f"cleanup: {e!r}")
            _CAPS["t"] = 0.0                    # the WiFi state has changed: describe it afresh next time

        _uninterrupted(cleanup)


_orig_doctor = ws.cmd_doctor


def cmd_doctor_x(a):
    _orig_doctor(a)
    ble_diag()


# ==========================================================================
# plug everything into the original program
# ==========================================================================
socket.gethostname = my_name          # the saved device name is used everywhere (CLI and window)
ws.default_recv_dir = my_recv_dir
ws.encode_presence = lambda name, rid: f"{name}|{rid}"
ws.BtPresence = BlePresence
ws.bt_discover = bt_discover_x
ws.find_sender = find_sender_x
ws.receive_session = receive_session_x
ws.do_send = do_send_x
ws.cmd_doctor = cmd_doctor_x
ws.cancel_receive = cancel_receive_x   # the window's Cancel button while receiving
ws.band_pref, ws.BAND_NAMES, ws.BANDS = band_pref, BAND_NAMES, BANDS
ws.ble_scanner = BleListener          # used by the window for live device discovery
ws.load_cfg, ws.save_cfg, ws.my_name = load_cfg, save_cfg, my_name


def open_window(paths=()):
    """The one place a window is opened: Qt (takes drops directly), or Tk when Qt can't be loaded."""
    try:
        try:
            from . import qt as window
        except ImportError as e:
            print(f"Qt window unavailable ({e}); run ./install.sh. Using the Tk window.", file=sys.stderr)
            from . import gui as window
    except ImportError as e:
        raise ws.ShareError(f"The window needs Qt or Tk (run ./install.sh): {e}")
    window.run(paths)


def cmd_gui_x(a=None):
    open_window()


ws.cmd_gui = cmd_gui_x

if __name__ == "__main__":
    ws.main()
