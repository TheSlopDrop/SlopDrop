#!/usr/bin/env python3
"""
slopDrop - send files from one Linux computer to another. Nobody types a password.

    window:    slopdrop                 (Send / Receive buttons; needs python3-tk)
    receiver:  slopdrop receive
    sender:    slopdrop send photo.jpg report.pdf

How it works
    1. The receiver waits, visible over Bluetooth (just its name - nothing connects over Bluetooth).
    2. The sender searches over Bluetooth and you pick the receiver.
    3. The sender starts a private temporary WiFi network. Its name and password are worked out from
       the receiver's Bluetooth identity, so nothing has to be typed or sent.
    4. The receiver sees that network, asks you to accept, joins it, and downloads the files.
    5. Everything is switched off and forgotten, your own WiFi comes back, and the program ends.

Needs: Python 3, NetworkManager (nmcli) and BlueZ (bluetoothctl). `iw` is used when present.
Trouble? `slopdrop doctor`, the Details button in the window, or add -v.
"""

import argparse
import hashlib
import hmac
import http.server
import json
import os
import queue
import re
import secrets
import select
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import admin

VERBOSE = False
HOOKS = {}  # the window plugs in here: status, progress, confirm, message, received
HOTSPOT_CON = "slopdrop-hotspot"
ACCEPT_TIMEOUT = 150  # how long the sender waits for the receiver to accept and join
WATCH_INTERVAL = 3  # how often the receiver looks for the sender's WiFi network
LOG = []


def dbg(text):
    LOG.append(time.strftime("%H:%M:%S ") + str(text))
    del LOG[:-400]
    if VERBOSE:
        print(f"  [{text}]")


def out(text=""):
    """Tell the person something (terminal, or the window)."""
    if HOOKS.get("message"):
        HOOKS["message"](text)
    else:
        print(text)


class ShareError(Exception):
    """A problem we can explain to the person in a sentence."""


class LinkError(ShareError):
    """The WiFi link couldn't be set up."""


class Cancelled(Exception):
    pass


# ==========================================================================
# small helpers
# ==========================================================================
def run(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True)
    except FileNotFoundError:
        return subprocess.CompletedProcess(cmd, 127, "", f"{cmd[0]}: command not found")


def clean(text, limit=60):
    """Make text received from the network safe to print."""
    return "".join(c for c in str(text) if c.isprintable())[:limit]


def human(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def safe_rel(name):
    """Clean a relative path such as folder/sub/file. Never absolute, never escapes."""
    parts = [p for p in name.replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts or ".." in parts or "\x00" in name:
        return None
    return "/".join(parts)


def safe_name(raw):
    """A client-supplied URL path, decoded and cleaned."""
    return safe_rel(urllib.parse.unquote(raw))


def unique_path(folder, name):
    p = folder / name
    p.parent.mkdir(parents=True, exist_ok=True)
    stem, suffix, parent, i = p.stem, p.suffix, p.parent, 1
    while p.exists():
        p = parent / f"{stem} ({i}){suffix}"
        i += 1
    return p


def collect_files(paths):
    """Turn files and folders into {relative name: path}, keeping folder structure."""
    files, tops = {}, set()
    for p in paths:
        top, i = p.name, 1
        while top in tops:
            top = f"{p.stem} ({i}){p.suffix}"
            i += 1
        tops.add(top)
        if p.is_file():
            files[top] = p
        elif p.is_dir():
            for root, dirs, names in os.walk(p):
                dirs[:] = sorted(d for d in dirs if not d.startswith("."))
                for n in sorted(names):
                    child = Path(root) / n
                    if child.is_file() and not n.startswith("."):
                        files[f"{top}/{child.relative_to(p).as_posix()}"] = child
    return files


def default_recv_dir():
    base = Path.home() / "Downloads"
    d = (base if base.is_dir() else Path.home()) / "slopDrop"
    d.mkdir(parents=True, exist_ok=True)
    return d


def free_port(start):
    for p in range(start, start + 50):
        s = socket.socket()
        try:
            s.bind(("0.0.0.0", p))
            return p
        except OSError:
            continue
        finally:
            s.close()
    raise ShareError(f"No free network port found near {start}.")


def derive_mac(base):
    try:
        mac = Path(f"/sys/class/net/{base}/address").read_text().strip()
        parts = [int(p, 16) for p in mac.split(":")]
    except (OSError, ValueError):
        parts = [2, 0, 0, 0, 0, 0]
    parts[0] = (parts[0] | 0x02) & 0xFE  # locally administered, unicast
    parts[5] ^= 1 + secrets.randbelow(254)
    return ":".join(f"{p:02x}" for p in parts)


def pick_subnet():
    """A private link-local /24 that nothing else on this computer uses."""
    routes = run(["ip", "-4", "route"]).stdout
    for _ in range(60):
        x = 30 + secrets.randbelow(200)
        if f"169.254.{x}." not in routes:
            return f"169.254.{x}.1", f"169.254.{x}.2"
    return "169.254.77.1", "169.254.77.2"


def freq_plans(freq):
    if freq is None:
        return [("a", 36), ("a", 149), ("bg", 6)]
    if freq == 2484:
        return [("bg", 14)]
    if freq < 3000:
        return [("bg", (freq - 2407) // 5)]
    if 5000 <= freq < 5950:
        return [("a", (freq - 5000) // 5)]
    raise LinkError("The current WiFi channel (6 GHz) can't be shared with a second network.")


def device_field(iface, field):
    return run(["nmcli", "-g", field, "device", "show", iface]).stdout.strip().split("\n")[0].split("|")[0]


def active_wifi_connection(iface):
    out = run(["nmcli", "-t", "-f", "NAME,DEVICE,TYPE", "connection", "show", "--active"]).stdout
    for line in out.splitlines():
        parts = line.rsplit(":", 2)
        if len(parts) == 3 and parts[1] == iface and parts[2] == "802-11-wireless":
            name = parts[0].replace("\\:", ":")
            if name != HOTSPOT_CON:
                return name
    return None


def restore(prev):
    if prev:
        run(["nmcli", "connection", "up", prev])


def iface_for_ip(ip):
    for line in run(["ip", "-4", "-o", "addr", "show"]).stdout.splitlines():
        m = re.match(r"\d+:\s+(\S+)\s+inet\s+" + re.escape(ip) + r"/", line)
        if m:
            return m.group(1)
    return None


def nm_unescape(v):
    return v.replace("\\:", ":").replace("\\\\", "\\")


def nm_secret(name, privileged=False):
    cmd = ["nmcli", "-s", "-g", "802-11-wireless-security.psk", "connection", "show", name]
    out = run(cmd).stdout.strip()
    if not out and privileged and privilege_prefix() is not None:
        out = run(privilege_prefix() + cmd).stdout.strip()
    return nm_unescape(out)


def hotspot_info(iface):
    """Name (and, if readable, password) of the hotspot running on this adapter."""
    out = run(["nmcli", "-t", "-f", "NAME,DEVICE,TYPE", "connection", "show", "--active"]).stdout
    for line in out.splitlines():
        parts = line.rsplit(":", 2)
        if len(parts) == 3 and parts[1] == iface and parts[2] == "802-11-wireless":
            name = nm_unescape(parts[0])
            ssid = nm_unescape(run(["nmcli", "-g", "802-11-wireless.ssid", "connection", "show", name]).stdout.strip())
            return ssid or None, nm_secret(name, privileged=True) or None
    return None, None


def wait_for_nm_device(iface, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        for line in run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE", "device"]).stdout.splitlines():
            d, t, s = (line.split(":") + ["", "", ""])[:3]
            if d == iface and t == "wifi":
                if s.startswith("unmanaged"):
                    run(["nmcli", "device", "set", iface, "managed", "yes"])
                elif not s.startswith("unavailable"):
                    run(["nmcli", "device", "set", iface, "autoconnect", "no"])
                    if s.startswith("connect"):
                        run(["nmcli", "device", "disconnect", iface])
                    return
        time.sleep(0.5)
    seen = ", ".join(l for l in run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE", "device"]).stdout.splitlines()
                     if l.startswith(("wfs", iface))) or "nothing"
    raise LinkError("the network manager did not make the second WiFi interface usable "
                    f"(it reports: {seen}). Many WiFi cards, most Intel ones included, only allow "
                    "one WiFi connection at a time")


def say(text):
    dbg(text)


def confirm(question, default=True, timeout=60):
    if HOOKS.get("confirm"):
        return HOOKS["confirm"](question, default)
    hint = "Y/n" if default else "y/N"
    if sys.stdin.isatty():
        print(f"{question} [{hint}] ", end="", flush=True)
        ready, _, _ = select.select([sys.stdin], [], [], timeout)
        if not ready:
            print()
            return False
        answer = sys.stdin.readline().strip().lower()
        return answer in ("y", "yes") or (answer == "" and default)
    for tool in (["zenity", "--question", "--no-markup", "--timeout", str(timeout), "--text"],
                 ["kdialog", "--yesno"]):
        if shutil.which(tool[0]):
            return subprocess.run(tool + [question]).returncode == 0
    return False


class Bar:
    """One-line progress bar with speed."""

    def __init__(self, label, total):
        self.label, self.total = label, max(int(total), 1)
        self.t0 = self.last = time.time()
        self.hist = [(self.t0, 0)]
        self.tty = sys.stdout.isatty() and not HOOKS.get("progress")
        utf = (sys.stdout.encoding or "").lower().startswith("utf")
        self.full, self.empty = ("\u2588", "\u2591") if utf else ("#", "-")
        self.mark = -1
        self.done = 0

    def update(self, done, force=False):
        now = time.time()
        self.done = done
        if not force and now - self.last < 0.2:
            return
        self.last = now
        self.hist.append((now, done))
        while len(self.hist) > 2 and now - self.hist[0][0] > 3:
            self.hist.pop(0)
        t0, b0 = self.hist[0]
        speed = (done - b0) / (now - t0) if now > t0 else 0
        pct = min(100, int(done * 100 / self.total))
        if HOOKS.get("progress"):
            HOOKS["progress"](self.label, done, self.total, speed)
            return
        if self.tty:
            fill = int(24 * pct / 100)
            sys.stdout.write(f"\r{self.label}  [{self.full * fill}{self.empty * (24 - fill)}] {pct:3d}%  "
                             f"{human(done)} / {human(self.total)}  {human(speed)}/s    ")
            sys.stdout.flush()
        elif pct // 10 != self.mark // 10:
            self.mark = pct
            print(f"{self.label} {pct}%  {human(speed)}/s", flush=True)

    def finish(self):
        self.update(self.total, force=True)
        if self.tty:
            print()
        secs = max(time.time() - self.t0, 0.001)
        return f"{human(self.total)} in {secs:.1f}s ({human(self.total / secs)}/s)"


def status(text):
    """A single status line that later gets replaced by the progress bar."""
    if HOOKS.get("status"):
        HOOKS["status"](text)
    elif sys.stdout.isatty():
        sys.stdout.write("\r" + text.ljust(79))
        sys.stdout.flush()
    else:
        print(text, flush=True)


def end_status():
    if HOOKS.get("status"):
        HOOKS["status"]("")
    elif sys.stdout.isatty():
        sys.stdout.write("\r" + " " * 79 + "\r")
        sys.stdout.flush()


# ==========================================================================
# what can this computer's WiFi do without disturbing its connection?
# ==========================================================================
def parse_combinations(text):
    """Read the 'valid interface combinations' block printed by `iw phy ... info`."""
    lines, grab = [], False
    for line in text.splitlines():
        if "valid interface combinations:" in line:
            grab = True
            continue
        if grab:
            if not line.strip() or not line.startswith(("\t\t", "    ")):
                break
            lines.append(line.strip())
    combos = []
    for item in re.split(r"(?:^|\s)\*\s+", " ".join(lines))[1:]:
        limits = [([t.strip() for t in g.split(",")], int(n))
                  for g, n in re.findall(r"#\{\s*([^}]+?)\s*\}\s*<=\s*(\d+)", item)]
        total = re.search(r"total\s*<=\s*(\d+)", item)
        chans = re.search(r"#channels\s*<=\s*(\d+)", item)
        combos.append({"limits": limits, "total": int(total.group(1)) if total else 99,
                       "channels": int(chans.group(1)) if chans else 1})
    return combos


def combo_fits(combo, needed):
    """Can this combination hold all of the interface types in `needed` at once?"""
    if len(needed) > combo["total"]:
        return False
    remaining = [n for _, n in combo["limits"]]

    def place(i):
        if i == len(needed):
            return True
        for k, (types, _) in enumerate(combo["limits"]):
            if needed[i] in types and remaining[k] > 0:
                remaining[k] -= 1
                if place(i + 1):
                    return True
                remaining[k] += 1
        return False

    return place(0)


def wifi_devices():
    out = run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE", "device"]).stdout
    devs = []
    for line in out.splitlines():
        d, t, s = (line.split(":") + ["", "", ""])[:3]
        if t == "wifi" and not d.startswith("wfs"):
            devs.append((d, s))
    return devs


def link_freq(iface):
    m = re.search(r"freq:\s*(\d+)", run(["iw", "dev", iface, "link"]).stdout)
    return int(m.group(1)) if m else None


def iw_ifaces():
    """Wireless interfaces as the kernel sees them (works even if NetworkManager ignores them)."""
    res, phy, cur = [], None, None
    for raw in run(["iw", "dev"]).stdout.splitlines():
        line = raw.strip()
        m = re.match(r"phy#(\d+)", line)
        if m:
            phy = int(m.group(1))
            continue
        if line.startswith("Interface "):
            cur = {"name": line.split(None, 1)[1], "phy": phy, "type": None, "freq": None}
            res.append(cur)
        elif cur:
            if line.startswith("type "):
                cur["type"] = line.split(None, 1)[1]
            m = re.match(r"channel \d+ \((\d+) MHz\)", line)
            if m:
                cur["freq"] = int(m.group(1))
    return res


def local_caps():
    """Describe how this computer can use WiFi without disturbing what it is doing now.
    mode 'free'   = an idle WiFi adapter exists, nothing to protect
         'shared' = the adapter is busy (connected, or running a hotspot): a virtual second
                    interface is needed
         'none'   = temporary WiFi links aren't possible here (see 'reason')"""
    out = {"mode": "none", "iface": None, "freq": None, "ap": False, "sta": False, "ap_multi": False,
           "sta_multi": False, "base_type": None, "reason": ""}
    nm = dict(wifi_devices())
    have_iw = bool(shutil.which("iw"))
    kern = {i["name"]: i for i in iw_ifaces() if not i["name"].startswith("wfs")} if have_iw else {}
    names = list(dict.fromkeys(list(nm) + list(kern)))
    names = [n for n in names if (kern.get(n, {}).get("type") or "managed") in ("managed", "AP")]
    if not names:
        out["reason"] = "no WiFi adapter was found (is WiFi switched on?)"
        return out
    for n in names:  # an idle adapter means there is nothing to protect
        k = kern.get(n, {})
        if nm.get(n, "").startswith("disconnected") and k.get("freq") is None \
                and (k.get("type") or "managed") == "managed":
            return dict(out, mode="free", iface=n, ap=True, sta=True, ap_multi=True, sta_multi=True)
    for n in names:
        k, state = kern.get(n, {}), nm.get(n, "")
        if not (state.startswith("connected") or k.get("type") == "AP" or k.get("freq") is not None):
            continue
        if not have_iw:
            out["reason"] = "the `iw` tool isn't installed (sudo apt install iw)"
            return out
        if k.get("phy") is None:
            continue
        base = "AP" if k.get("type") == "AP" else "managed"
        combos = parse_combinations(run(["iw", "phy", f"phy{k['phy']}", "info"]).stdout)
        ap, sta = [base, "AP"], [base, "managed"]
        return dict(out, mode="shared", iface=n, freq=k.get("freq") or link_freq(n), base_type=base,
                    ap=any(combo_fits(c, ap) for c in combos), sta=any(combo_fits(c, sta) for c in combos),
                    ap_multi=any(combo_fits(c, ap) and c["channels"] >= 2 for c in combos),
                    sta_multi=any(combo_fits(c, sta) and c["channels"] >= 2 for c in combos))
    out["reason"] = "the WiFi adapter is switched off or isn't managed by NetworkManager"
    return out


def public_caps(c):
    return {k: c[k] for k in ("mode", "freq", "ap", "sta", "ap_multi", "sta_multi", "base_type")}


def norm_caps(c):
    base = {"mode": "none", "freq": None, "ap": False, "sta": False, "ap_multi": False,
            "sta_multi": False, "base_type": None, "reason": ""}
    base.update(c or {})
    return base


def choose_roles(sender, receiver):
    """Decide who creates the temporary network. Returns (host, freq) or (None, None).
    Needs: host can run an access point, joiner can run a second client, and both ends
    can be on the same channel (a shared radio can only be on one channel at a time)."""
    sender, receiver = norm_caps(sender), norm_caps(receiver)
    for name, H, J in (("sender", sender, receiver), ("receiver", receiver, sender)):
        if not (H["ap"] and J["sta"]):
            continue
        hf = H["freq"] if H["mode"] == "shared" else None
        jf = J["freq"] if J["mode"] == "shared" else None
        if hf and jf and hf != jf:
            if H["ap_multi"]:
                return name, jf
            if J["sta_multi"]:
                return name, hf
            continue
        return name, hf or jf
    return None, None


# ==========================================================================
# admin helper: virtual interface + firewall, always undone afterwards
# ==========================================================================
def privilege_prefix():
    if os.geteuid() == 0:
        return []
    if HOOKS.get("confirm") and shutil.which("pkexec"):  # window mode: ask in a dialog, not the terminal
        return ["pkexec"]
    if (sys.stdin.isatty() or sys.stdout.isatty()) and shutil.which("sudo"):
        return ["sudo", "-p", "Password needed to set up WiFi sharing: "]
    if shutil.which("pkexec"):
        return ["pkexec"]
    return None


def _service_active(name):
    return bool(shutil.which("systemctl")) and run(["systemctl", "is-active", "--quiet", name]).returncode == 0


def firewall_kind():
    """Which firewall is in charge here: 'ufw', 'firewalld', 'iptables' or None."""
    if shutil.which("ufw") and _service_active("ufw"):
        return "ufw"
    if shutil.which("firewall-cmd") and _service_active("firewalld"):
        return "firewalld"
    if shutil.which("iptables"):
        return "iptables"
    return None


def link_helper_script(base, vif, mac, ports, fw_ifaces, kind, cons):
    """Root script. It prints READY, then waits; when our pipe closes (even after a crash)
    it removes everything it created: the virtual interface, the saved connection, firewall rules."""
    q = shlex.quote
    ifaces = " ".join(fw_ifaces or [vif or base])
    s = [f"BASE={q(base or '')}", f"VIF={q(vif or '')}", f"IFACES={q(ifaces)}", 'FWZONES=""', "cleanup() {"]
    s += [f"  nmcli connection delete {q(c)} >/dev/null 2>&1" for c in cons]
    if vif:
        s += ['  nmcli device disconnect "$VIF" >/dev/null 2>&1', '  iw dev "$VIF" del >/dev/null 2>&1']
    for p in ports:
        if kind == "ufw":
            s += [f'  for i in $IFACES; do ufw delete allow in on "$i" to any port {p} proto tcp >/dev/null 2>&1; done']
        elif kind == "iptables":
            s += [f'  for i in $IFACES; do iptables -D INPUT -i "$i" -p tcp --dport {p} -j ACCEPT >/dev/null 2>&1; done']
        elif kind == "firewalld":
            s += [f'  for z in $FWZONES; do firewall-cmd --zone="$z" --remove-port={p}/tcp >/dev/null 2>&1; done']
    s += ["  :", "}", "trap cleanup EXIT", "trap 'exit 0' HUP INT TERM"]
    if vif:
        s += ['iw dev "$BASE" interface add "$VIF" type managed >/dev/null 2>&1 || '
              '{ echo "FAIL the WiFi driver refused to create a second interface"; exit 1; }',
              f'ip link set dev "$VIF" address {q(mac)} >/dev/null 2>&1 || '
              '{ echo "FAIL could not give the second interface its own hardware address"; exit 1; }']
    for p in ports:
        if kind == "ufw":
            s += [f'for i in $IFACES; do ufw allow in on "$i" to any port {p} proto tcp >/dev/null 2>&1; done']
        elif kind == "iptables":
            s += [f'for i in $IFACES; do iptables -I INPUT -i "$i" -p tcp --dport {p} -j ACCEPT >/dev/null 2>&1; done']
    s += ["echo READY", "while read -r cmd; do"]
    if kind == "firewalld" and ports:
        s += ['  if [ "$cmd" = fw ]; then', '    for i in $IFACES; do',
              '      z=$(firewall-cmd --get-zone-of-interface="$i" 2>/dev/null)',
              '      if [ -n "$z" ]; then FWZONES="$FWZONES $z"']
        s += [f'        firewall-cmd --zone="$z" --add-port={p}/tcp >/dev/null 2>&1' for p in ports]
        s += ["      fi", "    done", "  fi"]
    s += ["  :", "done"]
    return "\n".join(s) + "\n"


class LinkHelper:
    def __init__(self):
        self.proc = None
        self.kind = None

    def start(self, base, vif, mac, ports, cons, fw_ifaces=None):
        prefix = privilege_prefix()
        if prefix is None:
            return False, "no way to get administrator rights (install sudo or polkit)"
        self.kind = firewall_kind() if ports else None
        script = link_helper_script(base, vif, mac, ports, fw_ifaces, self.kind, cons)
        # after the one-time setup the restricted helper does this without a password
        cmd = (admin.command(base, vif, mac, ports, self.kind) if os.geteuid() != 0 and admin.installed()
               else prefix + ["sh", "-c", script])
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            line = proc.stdout.readline().strip()
        except OSError as e:
            return False, str(e)
        if line == "READY":
            self.proc = proc
            if self.kind == "firewalld":
                self.send("fw")
            return True, ""
        return False, line[5:] if line.startswith("FAIL") else "administrator rights were not granted"

    def send(self, line):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.stdin.write(line + "\n")
                self.proc.stdin.flush()
            except OSError:
                pass

    def stop(self):
        if self.proc:
            try:
                self.proc.stdin.close()
                self.proc.wait(timeout=15)
            except Exception:
                self.proc.kill()
            self.proc = None


def sweep_profiles():
    """Delete connection profiles an earlier run left behind (crash, forced quit, older versions)."""
    if not shutil.which("nmcli"):
        return
    allowed = run(["nmcli", "-t", "general", "permissions"]).stdout
    if "settings.modify.system:yes" not in allowed:
        return
    rows = run(["nmcli", "-t", "-f", "NAME,ACTIVE", "connection", "show"]).stdout.splitlines()
    for row in rows:
        name, _, active = row.rpartition(":")
        if re.fullmatch(r"slopdrop-[0-9a-f]{6}", name) and active == "no":    # "yes": another window is using it
            run(["nmcli", "connection", "delete", name])


class TempLink:
    """One temporary WiFi link. Uses an idle adapter if there is one, otherwise a virtual second
    interface on the same adapter, so the normal connection stays up. As a last resort, and only
    if allowed, the normal connection (or a running hotspot) is paused and restored afterwards."""

    def __init__(self, caps, allow_pause=False):
        self.caps, self.allow_pause = caps, allow_pause
        self.helper = self.vif = self.iface = self.con = self.prev = self.kind = None
        self._closed = False

    def _choose(self, role, ap_freq=None):
        c = self.caps
        if c["mode"] == "free":
            return "direct"
        if c["mode"] == "shared":
            if role == "host":
                fits = c["ap"]
            else:  # a second client can only join a network on its own channel unless the radio does two
                fits = c["sta"] and (not c["freq"] or not ap_freq or c["freq"] == ap_freq or c["sta_multi"])
            if fits:
                return "virtual"
            if self.allow_pause:
                return "pause"
        raise LinkError("this computer's WiFi can't hold a second connection"
                        + (f" ({c['reason']})" if c.get("reason") else ""))

    def _prepare(self, role, ports, ap_freq=None):
        self.kind = self._choose(role, ap_freq)
        dbg(f"WiFi link ({role}): {self.kind}")
        base = self.caps["iface"]
        self.con = "slopdrop-" + secrets.token_hex(3)
        mac = None
        if self.kind == "virtual":
            if not shutil.which("iw"):
                raise LinkError("the `iw` tool is needed (sudo apt install iw)")
            self.vif = "wfs" + secrets.token_hex(2)
            mac = derive_mac(base)
        self.iface = self.vif or base
        if self.kind == "pause":
            self.prev = active_wifi_connection(base)
            dbg(f"pausing '{self.prev}' until the transfer ends")
        if self.kind == "virtual" or ports:
            self.helper = LinkHelper()
            ok, why = self.helper.start(base, self.vif, mac, list(ports), [self.con], [self.iface])
            if not ok:
                self.helper = None
                if self.kind == "virtual":
                    raise LinkError(f"could not create the second WiFi interface: {why}")
                dbg(f"firewall not adjusted: {why}")
        if self.vif:
            wait_for_nm_device(self.vif)

    def host(self, ssid, psk, host_ip, ports=()):
        self._prepare("host", ports)
        freq = self.caps.get("freq") if self.kind == "virtual" else None  # share the radio's current channel
        last = None
        for band, channel in freq_plans(freq):
            r = run(["nmcli", "connection", "add", "type", "wifi", "ifname", self.iface,
                     "con-name", self.con, "autoconnect", "no", "ssid", ssid,
                     "802-11-wireless.mode", "ap", "802-11-wireless.band", band,
                     "802-11-wireless.channel", str(channel),
                     "ipv4.method", "manual", "ipv4.addresses", host_ip + "/24", "ipv6.method", "disabled",
                     "wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", psk, "wifi-sec.proto", "rsn",
                     "wifi-sec.pairwise", "ccmp", "wifi-sec.group", "ccmp"])
            if r.returncode == 0:
                r = run(["nmcli", "connection", "up", self.con, "ifname", self.iface])
            dbg(f"network on band {band} channel {channel}: exit {r.returncode} {(r.stderr or '').strip()[:100]}")
            if r.returncode == 0:
                return
            run(["nmcli", "connection", "delete", self.con])
            last = r
        raise LinkError("could not start the temporary network: " + (last.stderr or last.stdout).strip())

    def join(self, ssid, psk, my_ip, ports=(), timeout=45, ap_freq=None):
        self._prepare("join", ports, ap_freq)
        r = run(["nmcli", "connection", "add", "type", "wifi", "ifname", self.iface, "con-name", self.con,
                 "autoconnect", "no", "ssid", ssid,
                 "ipv4.method", "manual", "ipv4.addresses", my_ip + "/24",
                 "ipv4.never-default", "yes", "ipv6.method", "disabled",
                 "wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", psk])
        if r.returncode != 0:
            raise LinkError("could not prepare the connection: " + (r.stderr or r.stdout).strip())
        end, last = time.time() + timeout, None
        while time.time() < end:
            run(["nmcli", "device", "wifi", "rescan", "ifname", self.iface])
            time.sleep(2)
            last = run(["nmcli", "connection", "up", self.con, "ifname", self.iface])
            if last.returncode == 0:
                return
            dbg(f"joining: {(last.stderr or last.stdout).strip()[:120]}")
            if "Secrets were required" in (last.stderr + last.stdout):
                raise LinkError("the network refused the connection")
        raise LinkError("could not join the network: " + ((last.stderr or last.stdout).strip() if last else ""))

    def close(self):
        """Take everything down and forget it: connection profile, virtual interface, firewall rule."""
        if self._closed:
            return
        self._closed = True
        if self.con:
            run(["nmcli", "connection", "down", self.con])
            run(["nmcli", "connection", "delete", self.con])
        if self.helper:
            self.helper.stop()
        if self.kind == "pause":
            restore(self.prev)


# ==========================================================================
# Bluetooth: who is nearby. (Nothing is ever connected or sent over Bluetooth.)
# ==========================================================================
BT_PREFIX = "WiFiShare:"
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|[\x01\x02]")
MAC = re.compile(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}")
PRESENCE = re.compile(r"^" + re.escape(BT_PREFIX) + r"(.+)\|([0-9a-f]{8})$")


def bt_supported():
    return bool(shutil.which("bluetoothctl"))


def btctl(*args, timeout=15, sudo_ok=True):
    """Run one bluetoothctl command. Returns (ok, text). Retries with admin rights if refused."""
    def go(prefix):
        try:
            r = subprocess.run(prefix + ["bluetoothctl", *args], capture_output=True, text=True,
                               timeout=timeout)
            return r.returncode == 0, ANSI.sub("", r.stdout + r.stderr)
        except subprocess.TimeoutExpired as e:
            out = e.stdout.decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
            return True, ANSI.sub("", out)
        except OSError:
            return False, ""

    ok, text = go([])
    if not ok or "Failed" in text:
        dbg(f"bluetoothctl {' '.join(args)}: {' '.join(text.split())[:160]}")
    if sudo_ok and (not ok or "Failed" in text):
        prefix = privilege_prefix()
        if prefix:
            ok, text = go(prefix)
    return ok and "Failed" not in text, text


def bt_show():
    info = {}
    for line in btctl("show", sudo_ok=False)[1].splitlines():
        m = re.match(r"\s*([A-Za-z]+):\s*(.*)", line)
        if m:
            info[m.group(1)] = m.group(2).strip()
    return info


def bt_power_on():
    if bt_show().get("Powered") != "yes":
        run(["rfkill", "unblock", "bluetooth"])
        btctl("power", "on")
    return bt_show().get("Powered") == "yes"


def bt_problem():
    """Why Bluetooth can't be used right now: None if it can, else (message, can_we_fix_it, command for the user)."""
    if not bt_supported():
        return "Bluetooth tools are missing (the bluez package).", False, ""
    info = bt_show()
    if info.get("Powered") == "yes":
        return None
    blocks = run(["rfkill", "list", "bluetooth"]).stdout if shutil.which("rfkill") else ""
    if "Hard blocked: yes" in blocks:
        return "Bluetooth is off by a hardware switch or airplane-mode key. Switch it on.", False, ""
    if shutil.which("systemctl") and not _service_active("bluetooth"):
        return "The Bluetooth service isn't running.", False, "sudo systemctl start bluetooth"
    if info or "Soft blocked: yes" in blocks:
        return "Bluetooth is turned off.", True, "rfkill unblock bluetooth && bluetoothctl power on"
    return "No Bluetooth adapter was found on this computer.", False, ""


def encode_presence(name, rid):
    return f"{BT_PREFIX}{clean(name.replace('|', '/'), 28) or 'computer'}|{rid}"


def decode_presence(text):
    m = PRESENCE.match(text.strip())
    return {"name": clean(m.group(1)) or "?", "rid": m.group(2)} if m else None


def bt_discover(secs=12, linger=3):
    """Find computers running `receive`. Stops a few seconds after the first one appears."""
    if not bt_supported():
        return []
    if not bt_power_on():
        raise ShareError("Bluetooth is switched off and couldn't be turned on.")
    cmd = ["bluetoothctl", "--timeout", str(secs), "scan", "on"]
    if shutil.which("stdbuf"):
        cmd = ["stdbuf", "-oL"] + cmd
    pat = re.compile(r"Device\s+(" + MAC.pattern + r")\s+(?:(?:Name|Alias):\s*)?(" + re.escape(BT_PREFIX) + r".+)")
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                start_new_session=True)
    except OSError:
        return []
    lines = queue.Queue()

    def reader():
        for line in proc.stdout:
            lines.put(line)
        lines.put(None)

    threading.Thread(target=reader, daemon=True).start()
    found, seen, start, first = {}, set(), time.time(), None

    def take(line):
        nonlocal first
        m = pat.search(line)
        peer = decode_presence(m.group(2)) if m else None
        if peer:
            peer["mac"] = m.group(1).upper()
            found[peer["mac"]] = peer  # one entry per device, newest name wins
            first = first or time.time()

    while time.time() - start < secs + 4:
        try:
            line = lines.get(timeout=0.3)
        except queue.Empty:
            line = ""
        if line is None:
            break
        line = ANSI.sub("", line).strip()
        seen.update(x.upper() for x in MAC.findall(line))
        take(line)
        if first and time.time() - first > linger:
            break
    try:  # stop the scan and anything it started
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(5)
    except Exception:
        proc.kill()
    btctl("scan", "off", sudo_ok=False, timeout=5)
    time.sleep(0.5)
    for line in btctl("devices", sudo_ok=False)[1].splitlines():  # names cached from earlier scans
        m = MAC.search(line)
        if m and m.group(0).upper() in seen:  # ...but only devices that are in range right now
            take(line.strip())
    dbg(f"scan: {len(seen)} devices seen, {len(found)} running slopDrop")
    return list(found.values())


def bt_forget(mac):
    if mac:
        btctl("remove", mac, sudo_ok=False)


class BtPresence:
    """Makes this computer visible over Bluetooth; stop() restores name, visibility and power."""

    def __init__(self):
        self.saved = {}

    def start(self, alias):
        info = bt_show()
        if not info:
            raise ShareError("No Bluetooth adapter found.")
        self.saved = {"alias": info.get("Alias", ""), "name": info.get("Name", ""),
                      "discoverable": info.get("Discoverable", "no"), "powered": info.get("Powered", "no"),
                      "timeout": re.search(r"\((\d+)\)", info.get("DiscoverableTimeout", ""))}
        if not bt_power_on():
            raise ShareError("Bluetooth is switched off and couldn't be turned on.")
        btctl("system-alias", alias)
        btctl("pairable", "on", sudo_ok=False)
        btctl("discoverable-timeout", "0")
        if not btctl("discoverable", "on")[0]:
            self.stop()
            raise ShareError("Couldn't make this computer visible over Bluetooth.")

    def stop(self):
        if not self.saved:
            return
        if self.saved.get("discoverable") != "yes":
            btctl("discoverable", "off", sudo_ok=False)
        t = self.saved.get("timeout")
        if t:
            btctl("discoverable-timeout", t.group(1), sudo_ok=False)
        alias = self.saved.get("alias", "")
        btctl("system-alias", "" if alias == self.saved.get("name") else alias, sudo_ok=False)
        if self.saved.get("powered") != "yes":
            btctl("power", "off", sudo_ok=False)
        self.saved = {}


def my_rid():
    """A stable 8-character identity for this computer's Bluetooth adapter, so a name a sender has
    cached from an earlier run is still correct."""
    m = MAC.search(btctl("show", sudo_ok=False)[1])
    seed = m.group(0).upper() if m else socket.gethostname() + secrets.token_hex(4)
    return hashlib.sha1(seed.encode()).hexdigest()[:8]


# ==========================================================================
# the file server (sender) and downloader (receiver) - these run over WiFi
# ==========================================================================
class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _text(self, code, body, ctype="text/plain; charset=utf-8"):
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _authorised(self):
        srv = self.server
        given = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("t", [""])[0]
        if not (given and secrets.compare_digest(given, srv.token)):
            return False
        ip = self.client_address[0]
        with srv.lock:  # only the first computer that proves itself is served
            if srv.owner is None:
                srv.owner = ip
        return srv.owner == ip

    def do_GET(self):
        self.server.seen.add(self.client_address[0])
        if not self._authorised():
            return self._text(403, "Forbidden\n")
        path = urllib.parse.urlsplit(self.path).path
        if path == "/api/list":
            data = [{"name": n, "size": p.stat().st_size} for n, p in self.server.files.items()]
            return self._text(200, json.dumps(data), "application/json")
        if path == "/api/done":
            self.server.confirmed.set()
            return self._text(200, "ok")
        if path.startswith("/files/"):
            return self._download(path[len("/files/"):])
        self._text(404, "Not found\n")

    def _download(self, raw):
        srv = self.server
        name = safe_name(raw)
        path = srv.files.get(name) if name else None
        if not path or not path.is_file():
            return self._text(404, "Not found\n")
        size = path.stat().st_size
        self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(size))
        self.end_headers()
        try:
            offset = 0
            with open(path, "rb") as f:
                while offset < size:
                    n = self.connection.sendfile(f, offset=offset, count=min(1 << 20, size - offset))
                    if not n:
                        break
                    offset += n
                    srv.add_sent(n)
            if offset == size:
                srv.mark_sent(name)
        except (BrokenPipeError, ConnectionResetError):
            dbg(f"transfer of {name} interrupted")


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, files, token):
        super().__init__(addr, Handler)
        self.files, self.token = files, token
        self.lock, self.owner = threading.Lock(), None
        self.seen, self.sent, self.sent_bytes = set(), set(), 0
        self.done_evt = threading.Event()
        self.confirmed = threading.Event()  # the receiver says it has everything

    def add_sent(self, n):
        with self.lock:
            self.sent_bytes += n

    def mark_sent(self, name):
        self.sent.add(name)
        if set(self.files) <= self.sent:
            self.done_evt.set()


def start_server(addr, files, token):
    """Bind (retrying while the new network address settles) and serve in the background."""
    for _ in range(20):
        try:
            srv = Server(addr, files, token)
            break
        except OSError:
            time.sleep(0.5)
    else:
        raise ShareError("Couldn't start the file server.")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def build_url(base, path, token):
    return f"{base}{path}?t={urllib.parse.quote(token)}"


def fetch_listing(base, token, tries=20, delay=1.0):
    for _ in range(tries):
        try:
            with urllib.request.urlopen(build_url(base, "/api/list", token), timeout=3) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 403:
                raise ShareError("The sender refused the connection.")
        except Exception:
            time.sleep(delay)
    raise ShareError("Connected to the sender's network but couldn't reach it.")


def download_all(base, token, listing, dest, label="Receiving"):
    dest.mkdir(parents=True, exist_ok=True)
    total = sum(int(f["size"]) for f in listing)
    bar, got = Bar(label, total), 0
    for f in listing:
        name = safe_name(f["name"]) or "file"
        target = unique_path(dest, name)
        part = target.with_name(target.name + ".part")
        try:
            with urllib.request.urlopen(build_url(base, "/files/" + urllib.parse.quote(f["name"]), token),
                                        timeout=30) as r, open(part, "wb") as out:
                while True:
                    chunk = r.read(262144)
                    if not chunk:
                        break
                    out.write(chunk)
                    got += len(chunk)
                    bar.update(got)
            if part.stat().st_size != int(f["size"]):
                raise ShareError("A file arrived incomplete.")
            part.rename(target)
        except Exception:
            part.unlink(missing_ok=True)
            if sys.stdout.isatty():
                print()
            raise
    return bar.finish()


# ==========================================================================
# which WiFi connection to use
# ==========================================================================
def local_nets():
    """[(interface, 'ip/prefix')] of the networks this computer is on right now."""
    out = run(["ip", "-4", "-o", "addr", "show", "scope", "global"]).stdout
    res = []
    for line in out.splitlines():
        m = re.match(r"\d+:\s+(\S+)\s+inet\s+(\d+\.\d+\.\d+\.\d+/\d+)", line)
        if m and not m.group(1).startswith(("docker", "veth", "br-", "virbr", "lo")):
            res.append((m.group(1), m.group(2)))
    return res




# ==========================================================================
# how the two computers find each other's WiFi
# Bluetooth only says who is nearby. The sender's network name and password are worked out from the
# receiver's Bluetooth identity (rid) and a random salt that is part of the network name, so both
# sides know everything without a single byte travelling over a Bluetooth connection.
# ==========================================================================
SSID_RE = re.compile(r"^wfs-([0-9a-f]{8})-([0-9a-f]{4})-(.*)$")


def derive_link(rid, salt):
    def h(label):
        return hmac.new(rid.encode(), f"{label}:{salt}".encode(), hashlib.sha256).hexdigest()

    n = int(salt, 16)
    x = 30 + n % 200
    return {"psk": h("psk")[:20], "token": h("token")[:16],
            "host_ip": f"169.254.{x}.1", "join_ip": f"169.254.{x}.2", "port": 47000 + (n >> 4) % 1000}


def port_free(port):
    s = socket.socket()
    try:
        s.bind(("0.0.0.0", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def new_link(rid, sender_name):
    """Pick a salt whose private address range and port are unused on this computer."""
    routes = run(["ip", "-4", "route"]).stdout
    for _ in range(120):
        salt = secrets.token_hex(2)
        d = derive_link(rid, salt)
        if d["host_ip"].rsplit(".", 1)[0] + "." in routes or not port_free(d["port"]):
            continue
        tag = re.sub(r"[^A-Za-z0-9_.-]", "", sender_name)[:14] or "sender"
        d.update(salt=salt, ssid=f"wfs-{rid}-{salt}-{tag}")
        return d
    raise ShareError("Couldn't find a free network address on this computer.")


def wifi_scan(iface):
    """[(network name, frequency MHz)] visible to this adapter."""
    run(["nmcli", "device", "wifi", "rescan", "ifname", iface])
    text = run(["nmcli", "-t", "-f", "SSID,FREQ", "device", "wifi", "list", "ifname", iface]).stdout
    res = []
    for line in text.splitlines():
        ssid, _, freq = line.rpartition(":")
        m = re.match(r"\s*(\d+)", freq)
        res.append((nm_unescape(ssid), int(m.group(1)) if m else None))
    return res


def find_sender(rid, ignored):
    """Look for a network named for us. Returns its details, or None."""
    for iface, _ in wifi_devices():
        for ssid, freq in wifi_scan(iface):
            m = SSID_RE.match(ssid)
            if m and m.group(1) == rid and m.group(2) not in ignored:
                return {"ssid": ssid, "salt": m.group(2), "freq": freq,
                        "sender": clean(m.group(3), 14) or "Another computer"}
    return None


def host_plan(caps):
    """Can this computer start a network? Returns True if its current WiFi must be paused to do it."""
    c = norm_caps(caps)
    if c["mode"] == "none":
        raise ShareError("This computer can't start a WiFi network: " + (c["reason"] or "no usable WiFi adapter") + ".")
    return not (c["mode"] == "free" or c["ap"])


# ==========================================================================
# receiver
# ==========================================================================
def receive_session(hit, recv_dir):
    """The sender's network is in the air. Ask, join, download. Returns 'ok', 'declined' or 'failed'."""
    rid_salt = hit["salt"]
    info = derive_link(hit["rid"], rid_salt)
    caps = local_caps()
    c = norm_caps(caps)
    fits = c["mode"] == "free" or (c["mode"] == "shared" and c["sta"] and (
        not c["freq"] or not hit["freq"] or c["freq"] == hit["freq"] or c["sta_multi"]))
    note = "" if fits else "  (Your WiFi will disconnect briefly during this.)"
    print()
    if not confirm(f"{hit['sender']} wants to send you files.{note} Accept?", default=False):
        out("Declined.")
        return "declined"
    status("Receiving  connecting...")
    tmp = None
    try:
        tmp = TempLink(caps, allow_pause=True)
        tmp.join(hit["ssid"], info["psk"], info["join_ip"], ap_freq=hit["freq"])
        base = f"http://{info['host_ip']}:{info['port']}"
        listing = fetch_listing(base, info["token"])
        end_status()
        summary = download_all(base, info["token"], listing, recv_dir)
        try:  # tell the sender we have everything
            urllib.request.urlopen(build_url(base, "/api/done", info["token"]), timeout=3).read()
        except Exception:
            pass
        out(f"Done. {summary}\nSaved in {recv_dir}")
        if HOOKS.get("received"):
            HOOKS["received"](str(recv_dir), listing)
        return "ok"
    except ShareError as e:
        end_status()
        out(f"Failed: {e}")
        return "failed"
    finally:
        if tmp:
            tmp.close()


class Receiver:
    """Visible over Bluetooth, and watching for the sender's WiFi network."""

    def __init__(self, name, recv_dir, done=None):
        self.name, self.recv_dir, self.done = name, recv_dir, done
        self.rid = my_rid()
        self.presence = BtPresence()
        self.stop_evt = threading.Event()
        self.ignored = set()

    def start(self):
        if not bt_supported():
            raise ShareError("Bluetooth support is missing (install the `bluez` package).")
        if not wifi_devices():
            raise ShareError("No WiFi adapter found. Is WiFi switched on, and is NetworkManager running?")
        self.presence.start(encode_presence(self.name, self.rid))
        threading.Thread(target=self._watch, daemon=True).start()

    def _watch(self):
        while not self.stop_evt.is_set():
            try:
                hit = find_sender(self.rid, self.ignored)
                if hit:
                    hit["rid"] = self.rid
                    dbg(f"sender's network seen: {hit['ssid']} ({hit['freq']} MHz)")
                    result = receive_session(hit, self.recv_dir())
                    self.ignored.add(hit["salt"])
                    if result == "ok" and self.done:
                        self.done.set()
            except Exception as e:
                dbg(f"watcher: {e!r}")
            self.stop_evt.wait(WATCH_INTERVAL)

    def stop(self):
        self.stop_evt.set()
        self.presence.stop()


def cmd_receive(a):
    global VERBOSE
    VERBOSE = a.verbose
    name = a.name or socket.gethostname()
    recv_dir = Path(a.dir).expanduser() if a.dir else default_recv_dir()
    done = threading.Event()
    rx = Receiver(name, lambda: recv_dir, done)
    rx.start()
    print(f"Waiting for a sender...  (visible as \"{name}\")")
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    try:
        while not done.wait(0.5):
            pass
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        rx.stop()


# ==========================================================================
# sender
# ==========================================================================
def choose_device(peers, want):
    if want:
        hits = [p for p in peers if want.lower() in p["name"].lower()]
        if len(hits) != 1:
            raise ShareError(f"No single device matches '{want}'.")
        print(f"Found: {hits[0]['name']}")
        return hits[0]
    if len(peers) == 1:
        print(f"Found: {peers[0]['name']}")
        if not sys.stdin.isatty() or confirm(f"Send to {peers[0]['name']}?"):
            return peers[0]
        raise Cancelled()
    print("Found:")
    for i, p in enumerate(peers, 1):
        print(f"  {i}. {p['name']}")
    if not sys.stdin.isatty():
        raise ShareError("Several devices found; choose one with --to NAME.")
    while True:
        try:
            choice = input("Send to which one? (number) ").strip()
        except EOFError:
            raise Cancelled()
        if choice.isdigit() and 1 <= int(choice) <= len(peers):
            return peers[int(choice) - 1]


def serve_and_wait(srv, total, peer_name, label="Sending"):
    """Wait for the receiver to join, show progress while it downloads, return a summary."""
    bar, start, last_bytes, last_move, finished_at = None, time.time(), 0, time.time(), None
    while True:
        if srv.seen and bar is None:
            end_status()
            bar = Bar(label, total)
        if bar:
            bar.update(min(srv.sent_bytes, total))
        if srv.sent_bytes != last_bytes:
            last_bytes, last_move = srv.sent_bytes, time.time()
        if not srv.seen and time.time() - start > ACCEPT_TIMEOUT:
            raise ShareError(f"{peer_name} didn't connect. It may have declined, or its WiFi couldn't "
                             "see this computer's network - try again with the two computers closer together.")
        if srv.seen and not srv.done_evt.is_set() and time.time() - last_move > 60:
            raise ShareError("The transfer stalled.")
        if srv.done_evt.is_set():  # everything was sent; give the receiver a moment to confirm
            finished_at = finished_at or time.time()
            if srv.confirmed.is_set() or time.time() - finished_at > 10:
                break
        time.sleep(0.2)
    return (bar or Bar(label, total)).finish()


def do_send(peer, files, name, total):
    """Send `files` to one discovered computer. Used by the terminal and by the window."""
    tmp = srv = None
    try:
        caps = local_caps()
        pause = host_plan(caps)
        if pause:
            what = ("Your WiFi hotspot will be switched off while sending (and back on afterwards)"
                    if norm_caps(caps)["base_type"] == "AP" else
                    "This computer's WiFi will disconnect until the transfer finishes")
            if not confirm(f"\n{what}. Continue?", default=False):
                raise Cancelled()
        status("Sending  setting up the WiFi connection...")
        link = new_link(peer["rid"], name)
        dbg(f"network {link['ssid']} on {link['host_ip']}:{link['port']}")
        tmp = TempLink(caps, allow_pause=pause)
        tmp.host(link["ssid"], link["psk"], link["host_ip"], ports=[link["port"]])
        srv = start_server((link["host_ip"], link["port"]), files, link["token"])
        status(f"Sending  waiting for {peer['name']} to accept...")
        summary = serve_and_wait(srv, total, peer["name"])
        out(f"Done. {summary}")
    except (Cancelled, KeyboardInterrupt):
        end_status()
        out("Cancelled.")
    finally:
        if srv:
            srv.shutdown()
            srv.server_close()
        if tmp:
            tmp.close()
        bt_forget(peer.get("mac"))


def cmd_send(a):
    global VERBOSE
    VERBOSE = a.verbose
    paths = [Path(os.path.expanduser(p)).resolve() for p in a.paths]
    missing = [p for p in paths if not p.exists()]
    if missing:
        raise ShareError(f"Can't find: {missing[0]}")
    files = collect_files(paths)
    if not files:
        raise ShareError("There are no files to send there (subfolders aren't included).")
    total = sum(p.stat().st_size for p in files.values())
    name = a.name or socket.gethostname()

    print("Finding device...")
    peers = bt_discover() or bt_discover(secs=20, linger=4)
    if not peers:
        raise ShareError("No device found. On the other computer run:  slopdrop receive")
    try:
        peer = choose_device(peers, a.to)
    except Cancelled:
        print("Cancelled.")
        return
    do_send(peer, files, name, total)


# ==========================================================================
# troubleshooting (not part of the normal flow)
# ==========================================================================
def cmd_doctor(a):
    global VERBOSE
    VERBOSE = True
    print("Tools: " + ", ".join(f"{t}={'yes' if shutil.which(t) else 'MISSING'}"
                                for t in ("nmcli", "iw", "ip", "bluetoothctl", "sudo", "pkexec", "ufw", "iptables")))
    info = bt_show() if shutil.which("bluetoothctl") else {}
    blocked = "blocked: yes" in run(["rfkill", "list", "bluetooth"]).stdout
    print("\nBluetooth (used only to see who is nearby):")
    print(f"  adapter: {info.get('Alias', 'NOT FOUND')}  powered: {info.get('Powered', '?')}  "
          f"blocked by rfkill: {'YES' if blocked else 'no'}  id: {my_rid() if info else '?'}")
    c = local_caps()
    print("\nWiFi:")
    print(f"  mode={c['mode']}  adapter={c['iface']}  channel={c['freq']}  in-use-as={c['base_type']}")
    print(f"  can host a second network: {c['ap']}    can join a second network: {c['sta']}")
    if c.get("reason"):
        print(f"  note: {c['reason']}")
    print(f"\nFirewall: {firewall_kind() or 'none detected'}")
    print(f"Networks: {', '.join(n for _, n in local_nets()) or 'none'}")


def cmd_btcheck(a):
    """Bluetooth visibility test. On one computer: `btcheck listen`; on the other: `btcheck connect`."""
    global VERBOSE
    VERBOSE = True
    cmd_doctor(a)
    if a.mode == "listen":
        presence = BtPresence()
        presence.start(encode_presence("btcheck", my_rid()))
        print("\nVisible over Bluetooth. On the other computer run:  slopdrop btcheck connect   (Ctrl+C to stop)")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        finally:
            presence.stop()
    elif a.mode == "connect":
        print("\nSearching...")
        peers = bt_discover() or bt_discover(secs=20, linger=4)
        if not peers:
            raise ShareError("Nothing found. Is `btcheck listen` (or `receive`) running on the other computer?")
        for p in peers:
            print(f"  OK: found {p['name']}  ({p['mac']})")
    else:
        print("\nTo test Bluetooth visibility between two computers:\n  computer 1:  slopdrop btcheck listen\n"
              "  computer 2:  slopdrop btcheck connect")


# ==========================================================================
# the window: Send / Receive, click on the computer to send to
# ==========================================================================
class App:
    def __init__(self, tk, ttk, filedialog, messagebox, tkfont):
        self.tk, self.ttk, self.fd, self.mb = tk, ttk, filedialog, messagebox
        try:
            self.root = tk.Tk()
        except tk.TclError as e:
            raise ShareError(f"Couldn't open a window ({e}). Use `send` and `receive` in the terminal instead.")
        self.root.title("slopDrop")
        self.root.geometry("440x540")
        self.root.minsize(380, 460)
        self.q = queue.Queue()
        self.name = socket.gethostname()
        self.files, self.worker, self.rx, self.scanning, self.last_folder = [], None, None, False, None
        self.recv_dir = default_recv_dir()
        self.lock, self.done_evt = threading.Lock(), threading.Event()
        self.mode = "send"
        self.frames = {}
        self._styles(tkfont)
        self.box = ttk.Frame(self.root, padding=24)
        self.box.pack(fill="both", expand=True)
        self._build()
        HOOKS.update(status=lambda t: self.post(self._status, t),
                     progress=lambda *a: self.post(self._progress, *a),
                     confirm=lambda q, d=True, t=60: self.call(self._ask, q),
                     message=lambda t: self.post(self._message, t),
                     received=lambda folder, listing: self.post(self._received, folder, listing))
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after(100, self._pump)
        self.show("home")

    # ---- plumbing: worker threads never touch widgets, they post to the main thread ----
    def post(self, fn, *args):
        self.q.put((fn, args, None))

    def call(self, fn, *args):
        ev, box = threading.Event(), []
        self.q.put((fn, args, (ev, box)))
        ev.wait()
        return box[0] if box else None

    def _pump(self):
        try:
            while True:
                fn, args, reply = self.q.get_nowait()
                try:
                    res = fn(*args)
                except Exception as e:
                    dbg(f"window error: {e!r}")
                    res = None
                if reply:
                    reply[1].append(res)
                    reply[0].set()
        except queue.Empty:
            pass
        self.root.after(100, self._pump)

    def _interrupt(self, thread):
        if thread and thread.is_alive():
            import ctypes
            ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(thread.ident),
                                                       ctypes.py_object(KeyboardInterrupt))

    # ---- looks ----
    def _styles(self, tkfont):
        ttk = self.ttk
        fam = tkfont.nametofont("TkDefaultFont").actual("family")
        st = ttk.Style(self.root)
        try:
            st.theme_use("clam")
        except self.tk.TclError:
            pass
        st.configure("Big.TButton", font=(fam, 14), padding=(16, 18))
        st.configure("Title.TLabel", font=(fam, 24, "bold"))
        st.configure("Head.TLabel", font=(fam, 15, "bold"))
        st.configure("Sub.TLabel", foreground="#666666")
        st.configure("Err.TLabel", foreground="#b00020")
        st.configure("Ok.TLabel", foreground="#1b7f3b")

    def _frame(self, key):
        f = self.ttk.Frame(self.box)
        self.frames[key] = f
        return f

    def show(self, key):
        for f in self.frames.values():
            f.pack_forget()
        self.frames[key].pack(fill="both", expand=True)

    def _build(self):
        ttk = self.ttk
        # home
        f = self._frame("home")
        ttk.Label(f, text="slopDrop", style="Title.TLabel").pack(pady=(40, 6))
        ttk.Label(f, text="Send files to a nearby Linux computer.\nNo passwords, no setup.",
                  style="Sub.TLabel", justify="center").pack(pady=(0, 40))
        ttk.Button(f, text="Send files", style="Big.TButton", command=self.start_send).pack(fill="x", pady=8)
        ttk.Button(f, text="Receive files", style="Big.TButton", command=self.start_recv).pack(fill="x", pady=8)

        # pick who to send to
        f = self._frame("pick")
        ttk.Label(f, text="Who do you want to send to?", style="Head.TLabel").pack(anchor="w")
        self.pick_info = ttk.Label(f, style="Sub.TLabel")
        self.pick_info.pack(anchor="w", pady=(2, 14))
        self.pick_status = ttk.Label(f, wraplength=380, justify="left")
        self.pick_status.pack(anchor="w", fill="x", pady=(0, 8))
        self.scan_bar = ttk.Progressbar(f, mode="indeterminate")
        self.peer_box = ttk.Frame(f)
        self.peer_box.pack(fill="x")
        bottom = ttk.Frame(f)
        bottom.pack(side="bottom", fill="x", pady=(16, 0))
        self.rescan_btn = ttk.Button(bottom, text="Scan again", command=self.scan)
        self.rescan_btn.pack(side="left")
        ttk.Button(bottom, text="Back", command=self.go_home).pack(side="right")

        # sending
        f = self._frame("send")
        self.s_title = ttk.Label(f, style="Head.TLabel", wraplength=380)
        self.s_title.pack(anchor="w")
        self.s_status = ttk.Label(f, wraplength=380, justify="left")
        self.s_status.pack(anchor="w", fill="x", pady=(14, 10))
        self.s_bar = ttk.Progressbar(f, mode="determinate", maximum=100)
        self.s_bar.pack(fill="x")
        self.s_detail = ttk.Label(f, style="Sub.TLabel")
        self.s_detail.pack(anchor="w", pady=6)
        ttk.Button(f, text="Details", command=self.show_details).pack(side="bottom", pady=(8, 0))
        self.s_cancel = ttk.Button(f, text="Cancel", command=self.cancel_send)
        self.s_back = ttk.Button(f, text="Done", command=self.go_home)

        # receiving
        f = self._frame("recv")
        ttk.Label(f, text="Ready to receive", style="Head.TLabel").pack(anchor="w")
        ttk.Label(f, text=f"Nearby computers can see this one as \u201c{self.name}\u201d.",
                  style="Sub.TLabel", wraplength=380, justify="left").pack(anchor="w", pady=(2, 10))
        row = ttk.Frame(f)
        row.pack(fill="x", pady=(0, 10))
        self.r_folder = ttk.Label(row, style="Sub.TLabel", wraplength=300, justify="left")
        self.r_folder.pack(side="left", fill="x", expand=True)
        ttk.Button(row, text="Change\u2026", command=self.change_folder).pack(side="right")
        self.r_status = ttk.Label(f, wraplength=380, justify="left")
        self.r_status.pack(anchor="w", fill="x", pady=(6, 10))
        self.r_bar = ttk.Progressbar(f, mode="determinate", maximum=100)
        self.r_bar.pack(fill="x")
        self.r_detail = ttk.Label(f, style="Sub.TLabel")
        self.r_detail.pack(anchor="w", pady=6)
        ttk.Button(f, text="Details", command=self.show_details).pack(side="bottom", pady=(8, 0))
        self.r_stop = ttk.Button(f, text="Stop receiving", command=self.stop_recv)
        self.r_stop.pack(side="bottom", fill="x")
        self.r_open = ttk.Button(f, text="Open folder", command=self.open_folder)
        self.w = {"send": (self.s_status, self.s_bar, self.s_detail),
                  "recv": (self.r_status, self.r_bar, self.r_detail)}

    # ---- what the worker threads report ----
    def _status(self, text):
        lbl = self.w[self.mode][0]
        text = re.sub(r"^(Sending|Receiving)\s+", "", re.sub(r"\s+", " ", text)).strip()
        text = (text[:1].upper() + text[1:]) if text else "Connected \u2013 transferring\u2026"
        lbl.configure(text=text, style="TLabel")

    def _progress(self, label, done, total, speed):
        _, bar, detail = self.w[self.mode]
        bar.configure(mode="determinate", value=min(100, done * 100 / max(total, 1)))
        detail.configure(text=f"{human(done)} of {human(total)}   \u00b7   {human(speed)}/s")
        self.w[self.mode][0].configure(text=f"{label}\u2026", style="TLabel")

    def _message(self, text, error=None):
        text = text.strip()
        if error is None:
            error = text.startswith(("Failed", "Couldn't"))
        ok = text.startswith(("Done", "Received"))
        self.w[self.mode][0].configure(text=text, style="Err.TLabel" if error else "Ok.TLabel" if ok else "TLabel")

    def _ask(self, question):
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(400, lambda: self.root.attributes("-topmost", False))
        self.root.bell()
        _, bar, detail = self.w[self.mode]
        bar.configure(value=0)
        detail.configure(text="")
        return bool(self.mb.askyesno("slopDrop", question.strip(), parent=self.root))

    def _received(self, folder, listing):
        self.last_folder = folder
        n = len(listing)
        self.r_open.pack(side="bottom", fill="x", pady=(0, 8), after=self.r_stop)
        self._message(f"Received {n} file{'s' if n != 1 else ''}. Still waiting for more \u2013 "
                      "press Stop when you're done.")

    # ---- navigation ----
    def go_home(self):
        if self.worker and self.worker.is_alive():
            return
        self.show("home")

    # ---- sending ----
    def start_send(self):
        paths = self.fd.askopenfilenames(title="Choose files to send")
        if not paths:
            return
        self.files = [Path(p) for p in paths]
        files = collect_files(self.files)
        total = sum(p.stat().st_size for p in files.values())
        n = len(files)
        self.pick_info.configure(text=f"{n} file{'s' if n != 1 else ''}  \u00b7  {human(total)}")
        self.show("pick")
        self.scan()

    def scan(self):
        if self.scanning:
            return
        self.scanning = True
        for child in self.peer_box.winfo_children():
            child.destroy()
        self.pick_status.configure(text="Looking for nearby computers\u2026 this can take up to half a minute.\n"
                                        "On the other computer, open slopDrop and press Receive files.",
                                   style="TLabel")
        self.rescan_btn.state(["disabled"])
        self.scan_bar.pack(fill="x", pady=(0, 12))
        self.scan_bar.start(12)

        def work():
            err = None
            try:
                peers = bt_discover() or bt_discover(secs=20, linger=4)
            except ShareError as e:
                peers, err = [], str(e)
            except Exception as e:
                peers, err = [], f"The Bluetooth search failed: {e}"
            self.post(self._peers, peers, err)

        threading.Thread(target=work, daemon=True).start()

    def _peers(self, peers, err):
        self.scanning = False
        self.scan_bar.stop()
        self.scan_bar.pack_forget()
        self.rescan_btn.state(["!disabled"])
        if err:
            self.pick_status.configure(text=err, style="Err.TLabel")
        elif not peers:
            self.pick_status.configure(text="No computers found. On the other computer, open slopDrop "
                                            "and press Receive files, then scan again.", style="TLabel")
        else:
            self.pick_status.configure(text="Click a computer to send to it:", style="TLabel")
            for peer in peers:
                self.ttk.Button(self.peer_box, text=peer["name"], style="Big.TButton",
                                command=lambda p=peer: self.send_to(p)).pack(fill="x", pady=4)

    def send_to(self, peer):
        self.mode = "send"
        self.s_title.configure(text=f"Sending to {peer['name']}")
        self.s_status.configure(text="Connecting\u2026", style="TLabel")
        self.s_bar.configure(value=0)
        self.s_detail.configure(text="")
        self.s_back.pack_forget()
        self.s_cancel.state(["!disabled"])
        self.s_cancel.pack(side="bottom", fill="x")
        self.show("send")
        paths = list(self.files)

        def work():
            try:
                files = collect_files(paths)
                total = sum(p.stat().st_size for p in files.values())
                do_send(peer, files, self.name, total)
            except ShareError as e:
                self.post(self._message, str(e), True)
            except KeyboardInterrupt:
                self.post(self._message, "Cancelled.", False)
            except Exception as e:
                self.post(self._message, f"Something went wrong: {e}", True)
            finally:
                self.post(self._send_finished)

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def _send_finished(self):
        self.worker = None
        self.s_cancel.pack_forget()
        self.s_back.pack(side="bottom", fill="x")

    def cancel_send(self):
        self.s_cancel.state(["disabled"])
        self.s_status.configure(text="Cancelling\u2026", style="TLabel")
        self._interrupt(self.worker)

    # ---- receiving ----
    def start_recv(self):
        self.mode = "recv"
        self.r_folder.configure(text=f"Saving to: {self.recv_dir}")
        self.r_status.configure(text="Starting Bluetooth\u2026", style="TLabel")
        self.r_bar.configure(value=0)
        self.r_detail.configure(text="")
        self.r_open.pack_forget()
        self.r_stop.configure(text="Stop receiving", command=self.stop_recv)
        self.r_stop.state(["disabled"])
        self.show("recv")

        def work():
            rx = Receiver(self.name, lambda: self.recv_dir)
            try:
                rx.start()
            except ShareError as e:
                self.post(self._recv_failed, str(e))
                return
            except Exception as e:
                self.post(self._recv_failed, f"Couldn't start: {e}")
                return
            self.rx = rx
            self.post(self._recv_ready)

        threading.Thread(target=work, daemon=True).start()

    def _recv_ready(self):
        self.r_status.configure(text="Waiting for a sender\u2026", style="TLabel")
        self.r_stop.state(["!disabled"])

    def _recv_failed(self, why):
        self._message(why, True)
        self.r_stop.configure(text="Back", command=self.go_home)
        self.r_stop.state(["!disabled"])

    def stop_recv(self):
        self.r_stop.state(["disabled"])
        self.r_status.configure(text="Switching Bluetooth visibility off\u2026", style="TLabel")
        rx, self.rx = self.rx, None

        def work():
            if rx:
                rx.stop()
            self.post(self.show, "home")

        threading.Thread(target=work, daemon=True).start()

    def change_folder(self):
        d = self.fd.askdirectory(title="Save received files in\u2026", initialdir=str(self.recv_dir))
        if d:
            self.recv_dir = Path(d)
            self.r_folder.configure(text=f"Saving to: {self.recv_dir}")

    def open_folder(self):
        if self.last_folder:
            try:
                subprocess.Popen(["xdg-open", self.last_folder], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                pass

    def show_details(self):
        top = self.tk.Toplevel(self.root)
        top.title("slopDrop - details")
        top.geometry("620x380")
        text = "\n".join(LOG) or "Nothing has happened yet."
        box = self.tk.Text(top, wrap="word")
        box.insert("1.0", text)
        box.see("end")
        box.pack(fill="both", expand=True, padx=8, pady=(8, 4))

        def copy():
            self.root.clipboard_clear()
            self.root.clipboard_append("\n".join(LOG))

        row = self.ttk.Frame(top)
        row.pack(fill="x", padx=8, pady=(0, 8))
        self.ttk.Button(row, text="Copy all", command=copy).pack(side="left")
        self.ttk.Button(row, text="Close", command=top.destroy).pack(side="right")

    # ---- leaving ----
    def close(self):
        if self.worker and self.worker.is_alive():
            if not self.mb.askyesno("slopDrop", "A transfer is in progress. Cancel it and quit?", parent=self.root):
                return
            self._interrupt(self.worker)
            self.worker.join(10)
        if self.rx:
            self.r_status.configure(text="Cleaning up\u2026", style="TLabel")
            self.root.update_idletasks()
            self.rx.stop()
            self.rx = None
        HOOKS.clear()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def cmd_gui(a=None):
    try:
        import tkinter as tk
        import tkinter.font as tkfont
        from tkinter import filedialog, messagebox, ttk
    except ImportError:
        raise ShareError("The window needs Tk. Install it with:  sudo apt install python3-tk\n"
                         "(Or use `slopdrop send FILE` and `slopdrop receive` in the terminal.)")
    App(tk, ttk, filedialog, messagebox, tkfont).run()


def main():
    if len(sys.argv) == 1:
        sys.argv.append("gui")
    ap = argparse.ArgumentParser(prog="slopdrop", description="Send files between Linux computers over WiFi, found over Bluetooth. "
                                             "No passwords, no setup.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("receive", help="wait for a sender and accept files")
    r.add_argument("--name", help="name shown to senders (default: this computer's name)")
    r.add_argument("--dir", help="where to save files (default: ~/Downloads/slopDrop)")
    r.add_argument("-v", "--verbose", action="store_true", help="show what is happening")
    r.set_defaults(func=cmd_receive)
    s = sub.add_parser("send", help="find a receiver over Bluetooth and send it files")
    s.add_argument("paths", nargs="+", help="files or folders to send")
    s.add_argument("--to", help="name of the receiving computer (asked if omitted)")
    s.add_argument("--name", help="name shown to the receiver (default: this computer's name)")
    s.add_argument("-v", "--verbose", action="store_true", help="show what is happening")
    s.set_defaults(func=cmd_send)
    sub.add_parser("gui", help="open the window (default)").set_defaults(func=cmd_gui)
    sub.add_parser("doctor", help="show what this computer can do (troubleshooting)").set_defaults(func=cmd_doctor)
    b = sub.add_parser("btcheck", help="test Bluetooth visibility between two computers")
    b.add_argument("mode", nargs="?", choices=["listen", "connect"])
    b.set_defaults(func=cmd_btcheck)
    a = ap.parse_args()
    try:
        a.func(a)
    except ShareError as e:
        print(f"\n{e}", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        print("\nCancelled.")
        sys.exit(130)


if __name__ == "__main__":
    main()
