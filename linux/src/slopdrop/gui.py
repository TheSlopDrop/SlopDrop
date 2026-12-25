"""
gui.py - the modern window (iOS / LocalSend style). Needs python3-tk (bundled in the AppImage).
"""
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path
from tkinter import filedialog

from . import aa
from . import core as ws
from .setup_ui import SetupMixin

LIGHT = dict(bg="#F2F2F7", card="#FFFFFF", text="#111111", sub="#6C6C70", line="#E5E5EA", track="#E5E5EA",
             pill="#FFFFFF", accent="#0A84FF", accent_hi="#3395FF", accent_lo="#0A6FDB", soft="#E3F0FF",
             green="#30D158", red="#FF453A", hover="#F7F7FA", off="#C7C7CC")
DARK = dict(bg="#000000", card="#1C1C1E", text="#FFFFFF", sub="#8E8E93", line="#38383A", track="#2C2C2E",
            pill="#636366", accent="#0A84FF", accent_hi="#3395FF", accent_lo="#0A6FDB", soft="#0B2A4A",
            green="#32D74B", red="#FF453A", hover="#2A2A2D", off="#3A3A3C")


def system_is_dark():
    for key in ("color-scheme", "gtk-theme"):
        try:
            out = subprocess.run(["gsettings", "get", "org.gnome.desktop.interface", key],
                                 capture_output=True, text=True, timeout=2).stdout.lower()
            if "dark" in out:
                return True
        except Exception:
            pass
    return False


def mix(c1, c2, t):
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def rrect(cv, x1, y1, x2, y2, r, **kw):
    r = max(0, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2, x2 - r, y2,
           x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return cv.create_polygon(pts, smooth=True, **kw)


def short(text, n=40):
    return text if len(text) <= n else text[:n - 1] + "\u2026"


# ==========================================================================
# widgets (all drawn on canvases so they can have rounded corners)
# ==========================================================================
class Btn(tk.Canvas):
    def __init__(self, master, app, text, command, kind="primary", height=46, bg=None, width=None):
        super().__init__(master, height=height, highlightthickness=0, bd=0, bg=bg or app.p["bg"], cursor="hand2",
                         **({"width": width} if width else {}))
        self.app, self.text, self.cmd, self.kind = app, text, command, kind
        self.hover = self.down = False
        self.enabled = True
        self.bind("<Configure>", lambda e: self.draw())
        self.bind("<Enter>", lambda e: self._set(hover=True))
        self.bind("<Leave>", lambda e: self._set(hover=False, down=False))
        self.bind("<ButtonPress-1>", lambda e: self._set(down=True))
        self.bind("<ButtonRelease-1>", self._release)

    def _set(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)
        self.draw()

    def _release(self, e):
        was = self.down
        self._set(down=False)
        if was and self.enabled and 0 <= e.x <= self.winfo_width() and 0 <= e.y <= self.winfo_height():
            self.cmd()

    def set_text(self, text):
        self.text = text
        self.draw()

    def draw(self):
        p = self.app.p
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        if w < 4:
            return
        fill, fg = {
            "primary": (p["accent_lo"] if self.down else p["accent_hi"] if self.hover else p["accent"], "#FFFFFF"),
            "soft": (mix(p["soft"], p["accent"], 0.18 if self.down else 0.08 if self.hover else 0), p["accent"]),
            "danger": (mix(p["red"], p["card"], 0.85), p["red"]),
            "plain": (None, p["accent"]),
        }[self.kind]
        if not self.enabled:
            fill, fg = p["track"], p["sub"]
        if fill:
            self._img = aa.rrect(w - 2, h - 2, int(h / 2), fill)             # full pill, smooth edges
            if self._img:
                self.create_image(1, 1, image=self._img, anchor="nw")
            else:
                rrect(self, 1, 1, w - 1, h - 1, h / 2, fill=fill, outline="")
        self.create_text(w / 2, h / 2, text=self.text, fill=fg, font=self.app.font(12, True))


class Card(tk.Canvas):
    """A rounded white card; put widgets in card.inner (their bg must be app.p['card'])."""

    def __init__(self, master, app, pad=18):
        super().__init__(master, highlightthickness=0, bd=0, bg=app.p["bg"])
        self.app, self.pad = app, pad
        self.inner = tk.Frame(self, bg=app.p["card"])
        self.win = self.create_window(pad, pad, window=self.inner, anchor="nw")
        self.bind("<Configure>", self._cfg)
        self.inner.bind("<Configure>", self._inner)

    def _cfg(self, e):
        self.itemconfigure(self.win, width=max(e.width - 2 * self.pad, 10))
        self._bg(e.width, e.height)

    def _inner(self, e):
        self.configure(height=self.inner.winfo_reqheight() + 2 * self.pad)

    def _bg(self, w, h):
        self.delete("bg")
        self._img = aa.rrect(w - 2, h - 2, 24, self.app.p["card"])
        if self._img:
            self.create_image(1, 1, image=self._img, anchor="nw", tags="bg")
        else:
            rrect(self, 1, 1, w - 1, h - 1, 24, fill=self.app.p["card"], outline="", tags="bg")
        self.tag_lower("bg")


class Radar(tk.Canvas):
    """The phone/computer icon with pulsing rings. on=False greys it out; command makes it clickable."""

    def __init__(self, master, app, size=240, active=True, on=True, command=None):
        super().__init__(master, width=size, height=size, highlightthickness=0, bd=0, bg=app.p["bg"],
                         cursor="hand2" if command else "")
        self.app, self.size, self.active, self.on, self.t, self._job = app, size, active, on, 0.0, None
        self._img = None
        if command:
            self.bind("<Button-1>", lambda e: command())
        self.bind("<Destroy>", self._gone)
        self._tick()

    def _gone(self, e):
        if e.widget is self and self._job:
            try:
                self.after_cancel(self._job)
            except tk.TclError:
                pass
            self._job = None

    def _tick(self):
        try:
            self._draw()
            self.t = (self.t + 0.012) % 1
            self._job = self.after(45, self._tick)
        except tk.TclError:
            pass

    def _draw(self):
        p, s = self.app.p, self.size
        glyph = "#FFFFFF" if (self.on or p is LIGHT) else p["sub"]
        spr = aa.radar(s, self.t, self.active, self.on, p["accent"], p["bg"], p["off"], glyph)
        if spr:
            if spr is not self._img:                # a still icon is not redrawn 22 times a second
                self._img = spr
                self.delete("all")
                self.create_image(0, 0, image=spr, anchor="nw")
            return
        self.delete("all")
        c, core = s / 2, s * 0.15
        if self.active and self.on:
            for f in sorted((((self.t + i / 3) % 1) for i in range(3)), reverse=True):
                r = core + (c - core - 2) * f
                self.create_oval(c - r, c - r, c + r, c + r, fill=mix(p["accent"], p["bg"], 0.84 + 0.16 * f), outline="")
        self.create_oval(c - core, c - core, c + core, c + core, fill=p["accent"] if self.on else p["off"], outline="")
        fg = "#FFFFFF" if (self.on or p is LIGHT) else p["sub"]
        w, h = core * 0.62, core * 1.0
        rrect(self, c - w / 2, c - h / 2, c + w / 2, c + h / 2, w * 0.22, fill="", outline=fg, width=2)
        self.create_line(c - w * 0.16, c + h * 0.3, c + w * 0.16, c + h * 0.3, fill=fg, width=2, capstyle="round")


class Ring(tk.Canvas):
    def __init__(self, master, app, size=240):
        super().__init__(master, width=size, height=size, highlightthickness=0, bd=0, bg=app.p["bg"])
        self.app, self.size = app, size
        self.progress, self.big, self.small, self.state = 0.0, "0%", "", 0
        self.draw()

    def set(self, progress=None, big=None, small=None, state=None):
        if progress is not None:
            self.progress = max(0.0, min(1.0, progress))
        if big is not None:
            self.big = big
        if small is not None:
            self.small = small
        if state is not None:
            self.state = state
        self.draw()

    def draw(self):
        p, s = self.app.p, self.size
        self.delete("all")
        w = s * 0.07
        box = (w, w, s - w, s - w)
        col = p["green"] if self.state == 1 else p["red"] if self.state == 2 else p["accent"]
        steps = 0 if self.state in (1, 2) else int(self.progress * 1000)
        self._img = aa.ring(s, steps, self.state, p["track"], col)
        if self._img:                               # smooth ring (and tick) from the drawing module
            self.create_image(0, 0, image=self._img, anchor="nw")
        else:
            self.create_oval(*box, outline=p["track"], width=w)
            if self.state in (1, 2):
                self.create_oval(*box, outline=col, width=w)
            elif self.progress > 0.003:
                self.create_arc(*box, start=90, extent=-359.9 * self.progress, style="arc", outline=col, width=w)
            if self.state == 1:
                self.create_line(s * .31, s * .52, s * .45, s * .65, s * .70, s * .37, fill=col, width=w * 1.1,
                                 capstyle="round", joinstyle="round")
        if self.state == 1:
            pass
        elif self.state == 2:
            self.create_text(s / 2, s / 2, text="!", fill=col, font=self.app.font(int(s * 0.22), True))
        else:
            self.create_text(s / 2, s * 0.47, text=self.big, fill=p["text"], font=self.app.font(int(s * 0.14), True))
            self.create_text(s / 2, s * 0.63, text=self.small, fill=p["sub"], font=self.app.font(int(s * 0.05)))


class Seg(tk.Canvas):
    def __init__(self, master, app, labels, command, width=260, height=38):
        super().__init__(master, width=width, height=height, highlightthickness=0, bd=0, bg=app.p["bg"],
                         cursor="hand2")
        self.app, self.labels, self.cmd, self.sel, self.w, self.h = app, labels, command, 0, width, height
        self.bind("<Button-1>", self._click)
        self.draw()

    def _click(self, e):
        i = min(len(self.labels) - 1, int(e.x / (self.w / len(self.labels))))
        if i != self.sel:
            self.cmd(i)

    def select(self, i):
        self.sel = i
        self.draw()

    def draw(self):
        p = self.app.p
        self.delete("all")
        self._imgs = [aa.rrect(self.w, self.h, int(self.h / 2), p["track"])]
        if self._imgs[0]:
            self.create_image(0, 0, image=self._imgs[0], anchor="nw")
        else:
            rrect(self, 0, 0, self.w, self.h, self.h / 2, fill=p["track"], outline="")
        seg = (self.w - 6) / len(self.labels)
        for i, name in enumerate(self.labels):
            x1 = 3 + i * seg
            if i == self.sel:
                pill = aa.rrect(int(round(seg)), self.h - 6, int((self.h - 6) / 2), p["pill"])
                if pill:
                    self._imgs.append(pill)
                    self.create_image(int(round(x1)), 3, image=pill, anchor="nw")
                else:
                    rrect(self, x1, 3, x1 + seg, self.h - 3, (self.h - 6) / 2, fill=p["pill"], outline="")
            self.create_text(x1 + seg / 2, self.h / 2, text=name, fill=p["text"] if i == self.sel else p["sub"],
                             font=self.app.font(11, True))


class Row(tk.Canvas):
    def __init__(self, master, app, title, subtitle, initial, command):
        super().__init__(master, height=72, highlightthickness=0, bd=0, bg=app.p["bg"], cursor="hand2")
        self.app, self.title, self.sub, self.initial, self.cmd, self.hover = app, title, subtitle, initial, command, False
        self.bind("<Configure>", lambda e: self.draw())
        self.bind("<Enter>", lambda e: self._h(True))
        self.bind("<Leave>", lambda e: self._h(False))
        self.bind("<ButtonRelease-1>", lambda e: self.cmd())

    def _h(self, v):
        self.hover = v
        self.draw()

    def draw(self):
        p = self.app.p
        self.delete("all")
        w = self.winfo_width()
        if w < 4:
            return
        bg_color = p["hover"] if self.hover else p["card"]
        self._imgs = [aa.rrect(w - 2, 70, 35, bg_color), aa.disc(44, p["accent"])]
        if self._imgs[0] and self._imgs[1]:
            self.create_image(1, 1, image=self._imgs[0], anchor="nw")
            self.create_image(18, 14, image=self._imgs[1], anchor="nw")
        else:
            rrect(self, 1, 1, w - 1, 71, 36, fill=bg_color, outline="")
            self.create_oval(18, 14, 62, 58, fill=p["accent"], outline="")
        self.create_text(40, 36, text=self.initial, fill="#FFFFFF", font=self.app.font(14, True))
        self.create_text(80, 26, text=short(self.title, 28), anchor="w", fill=p["text"], font=self.app.font(12, True))
        self.create_text(80, 47, text=self.sub, anchor="w", fill=p["sub"], font=self.app.font(10))
        self.create_text(w - 22, 36, text="\u203a", fill=p["sub"], font=self.app.font(20))


def icon_circle(master, app, size, fill, bg, draw):
    cv = tk.Canvas(master, width=size, height=size, highlightthickness=0, bd=0, bg=bg)
    spr = aa.arrow_icon(size, fill, draw.color, draw.direction) if hasattr(draw, "direction") else None
    if spr:                                         # smooth version
        cv._img = spr
        cv.create_image(0, 0, image=spr, anchor="nw")
        return cv
    cv.create_oval(0, 0, size - 1, size - 1, fill=fill, outline="")
    draw(cv, size)
    return cv


def arrow(direction, color):
    def draw(cv, s):
        c, k = s / 2, s * 0.17
        sign = -1 if direction == "up" else 1
        cv.create_line(c, c - sign * k * 1.6, c, c + sign * k * 1.6, fill=color, width=4, capstyle="round")
        cv.create_line(c - k * 1.1, c + sign * k * 0.5, c, c + sign * k * 1.7, c + k * 1.1, c + sign * k * 0.5,
                       fill=color, width=4, capstyle="round", joinstyle="round")
    draw.color, draw.direction = color, direction
    return draw


# ==========================================================================
# the app
# ==========================================================================
class ModernApp(SetupMixin):
    def __init__(self, paths=()):
        try:
            self.root = tk.Tk(baseName="slopdrop", className="Slopdrop")   # WM_CLASS: how the dock finds our icon
        except tk.TclError as e:
            raise ws.ShareError(f"Couldn't open a window ({e}). Use `send` and `receive` in the terminal instead.")
        self.p = DARK if system_is_dark() else LIGHT
        fams = set(tkfont.families())
        self.fam = next((f for f in ("SF Pro Text", "Inter", "Segoe UI", "Ubuntu", "Cantarell", "Noto Sans",
                                      "DejaVu Sans") if f in fams), tkfont.nametofont("TkDefaultFont").actual("family"))
        self.root.title("slopDrop")
        self._set_icon()
        self.root.geometry("460x740")
        self.root.minsize(420, 640)
        self.root.configure(bg=self.p["bg"])
        self.q = queue.Queue()
        self.name = socket.gethostname()
        self.files, self.paths = {}, []
        self.dnd = self.enable_drop()
        self.wayland, self.drop_proc = bool(os.environ.get("WAYLAND_DISPLAY")), None
        self.root.after(600, self.check_system)
        self.root.after(900, self.check_admin_setup)
        self.root.after(2500, self.offer_share_menu)
        self.worker = None
        # receiver start/stop run one after another on a single thread, so quick toggling can't cross them over
        self.rx_ops, self.rx_gen, self.rx_live = queue.Queue(), 0, None
        threading.Thread(target=self._rx_worker, daemon=True).start()
        self.picking = False
        self.send_after_pick = None     # a device tapped before any file was chosen
        self.path_info = {}             # path -> (file count, bytes), so re-drawing doesn't walk folders again
        self.recv_dir = ws.default_recv_dir()
        self.last_folder = None
        self.tab = 0
        self.mode = "send"
        self.in_transfer = False
        self.scan_gen = 0
        self.scanner = None
        self.scanning = False
        self.scan_err = None
        self.peers = {}
        self.peers_key = None
        self.nearby = None
        self.tx = {}
        self.tx_msg = None
        self.rx_on = False
        self.recv_busy = False
        self.recv_err = False
        self.recv_status = ""
        self.rx_cancelling = False
        self.r = {}

        head = tk.Frame(self.root, bg=self.p["bg"])
        head.pack(fill="x", padx=24, pady=(16, 6))
        self.lbl(head, "slopDrop", 11, True, color=self.p["sub"]).pack(side="left")
        d = self.lbl(head, "Details", 10, color=self.p["accent"])
        d.configure(cursor="hand2")
        d.bind("<Button-1>", lambda e: self.show_details())
        d.pack(side="right")
        self.seg_row = tk.Frame(self.root, bg=self.p["bg"])
        self.seg_row.pack(fill="x", pady=(4, 10))
        self.seg = Seg(self.seg_row, self, ["Send", "Receive"], self.show_tab)
        self.seg.pack()
        self.stage = tk.Frame(self.root, bg=self.p["bg"])
        self.stage.pack(fill="both", expand=True)

        ws.HOOKS.update(status=lambda t: self.post(self._status, t),
                        progress=lambda *a: self.post(self._progress, *a),
                        confirm=lambda q, d=True, t=60: self.call(self._ask, q, ws.ACCEPT_TIMEOUT),
                        message=lambda t: self.post(self._message, t),
                        received=lambda folder, listing: self.post(self._received, folder, listing))
        ws.HOOKS["dismiss"] = lambda: self.post(self._dismiss_ask)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after(100, self._pump)
        self.show_tab(0)
        if paths:                       # "Open with slopDrop" / slopdrop photo.jpg
            self.set_files(list(paths))

    # ---------------------------------------------------------------- plumbing
    def post(self, fn, *args):
        self.q.put((fn, args, None))

    def call(self, fn, *args):
        ev, box = threading.Event(), []
        self.q.put((fn, args, (ev, box)))
        ev.wait()
        return box[0] if box else None

    def _pump(self):
        # schedule the next round FIRST: the Accept dialog runs a nested event loop inside this one, and messages
        # such as "the sender cancelled, close the dialog" must still get through while it is open
        self.root.after(100, self._pump)
        try:
            while True:
                fn, args, reply = self.q.get_nowait()
                try:
                    res = fn(*args)
                except Exception as e:
                    ws.dbg(f"window error: {e!r}")
                    res = None
                if reply:
                    reply[1].append(res)
                    reply[0].set()
        except queue.Empty:
            pass

    def _interrupt(self, thread):
        if thread and thread.is_alive():
            import ctypes
            ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(thread.ident), ctypes.py_object(KeyboardInterrupt))

    def _set_icon(self):
        """Several sizes, so the window manager picks the sharpest one for the title bar, switcher and dock."""
        try:
            folder = Path(__file__).with_name("assets")
            self._icons = [tk.PhotoImage(file=str(folder / f"icon-{n}.png")) for n in (256, 64, 32, 16)
                           if (folder / f"icon-{n}.png").exists()]
            if self._icons:
                self.root.iconphoto(True, *self._icons)
        except tk.TclError as e:
            ws.dbg(f"window icon: {e}")

    def font(self, size, bold=False):
        return (self.fam, size, "bold") if bold else (self.fam, size)

    def lbl(self, parent, text, size=11, bold=False, color=None, justify="left", wrap=None):
        return tk.Label(parent, text=text, font=self.font(size, bold), fg=color or self.p["text"],
                        bg=parent.cget("bg"), justify=justify, anchor="w" if justify == "left" else "center",
                        wraplength=wrap or 0)

    def clear_stage(self):
        for w in self.stage.winfo_children():
            w.destroy()
        self.nearby = None
        self.r = {}

    # ---------------------------------------------------------------- tabs
    def show_tab(self, i):
        if self.in_transfer:
            return
        switched = i != self.tab
        self.tab = i
        self.seg.select(i)
        if i != 0:
            self.stop_scan()
        elif switched and self.rx_on and not self.recv_busy:
            self.stop_recv()
        self.clear_stage()
        (self.tab_send if i == 0 else self.tab_recv)()
        if i == 1 and switched and not self.rx_on:
            self.start_recv()           # one click less: opening Receive makes this computer visible

    def header(self, wrap, title, sub):
        self.lbl(wrap, title, 26, True).pack(anchor="w", pady=(4, 0))
        self.lbl(wrap, sub, 11, color=self.p["sub"]).pack(anchor="w", pady=(2, 16))

    # ---------------------------------------------------------------- SEND tab
    def tab_send(self):
        p = self.p
        wrap = tk.Frame(self.stage, bg=p["bg"])
        wrap.pack(fill="both", expand=True, padx=24)
        self.header(wrap, "Send", "Tap a device and pick files, or pick files first.")
        self.chips(wrap).pack(anchor="w", pady=(0, 14))
        card = Card(wrap, self)
        card.pack(fill="x")
        inn = card.inner
        if not self.files:
            self.lbl(inn, "No files selected", 14, True, justify="center").pack(fill="x")
            hint = "Or drag files here." if self.dnd and not self.wayland else "Documents, photos, videos \u2013 anything."
            self.lbl(inn, hint, 10, color=p["sub"], justify="center").pack(fill="x", pady=(2, 10))
            row = tk.Frame(inn, bg=p["card"])
            row.pack(fill="x")
            for col, (text, cmd, kind) in enumerate((("Choose files", self.choose_files, "primary"),
                                                     ("Choose a folder", self.choose_folder, "soft"))):
                row.columnconfigure(col, weight=1, uniform="half")
                btn = Btn(row, self, text, cmd, kind, height=42, bg=p["card"])
                btn.config(width=1)
                btn.grid(row=0, column=col, sticky="ew", padx=3)
            if self.wayland:
                Btn(inn, self, "Drag and drop window", self.open_drop_window, "soft", height=40,
                    bg=p["card"]).pack(fill="x", pady=(8, 0), padx=3)
            self.nearby_section(wrap)
            return
        total = sum(self.info(path)[1] for path in self.paths)
        n = len(self.files)
        self.lbl(inn, f"{n} file{'s' if n != 1 else ''}", 16, True).pack(fill="x")
        self.lbl(inn, ws.human(total), 10, color=p["sub"]).pack(fill="x", pady=(0, 6))
        if self.wayland:
            Btn(inn, self, "Drag and drop window", self.open_drop_window, "soft", bg=p["card"]).pack(fill="x", pady=(0, 8))
        holder = tk.Frame(inn, bg=p["card"])
        holder.pack(fill="x")
        box = tk.Listbox(holder, height=min(4, len(self.paths)), selectmode="extended", activestyle="none", font=("TkDefaultFont", 11),
                         bg=p["card"], fg=p["sub"], relief="flat", highlightthickness=0)
        bar = tk.Scrollbar(holder, command=box.yview)
        box.config(yscrollcommand=bar.set)
        for path in self.paths:
            count, size = self.info(path)
            size = ws.human(size)
            extra = f"{count} file{'s' if count != 1 else ''}, " if path.is_dir() else ""
            box.insert("end", f"{short(path.name, 30)}{'/' if path.is_dir() else ''}   ({extra}{size})")
        box.pack(side="left", fill="x", expand=True)
        if len(self.paths) > 4:
            bar.pack(side="right", fill="y")
        box.bind("<Delete>", lambda e: self.remove_selected(box))
        for actions in ((("Add files", self.choose_files, "soft"), ("Add folder", self.choose_folder, "soft")),
                        (("Remove selected", lambda: self.remove_selected(box), "soft"), ("Clear", self.clear_files, "danger"))):
            row = tk.Frame(inn, bg=p["card"])
            row.pack(fill="x", pady=(8, 0))
            for col, (text, cmd, kind) in enumerate(actions):
                row.columnconfigure(col, weight=1, uniform="half")
                btn = Btn(row, self, text, cmd, kind, height=40, bg=p["card"])
                btn.config(width=1)  # let the grid share the width equally
                btn.grid(row=0, column=col, sticky="ew", padx=3)
        self.nearby_section(wrap)

    def nearby_section(self, wrap):
        p = self.p
        self.lbl(wrap, "NEARBY DEVICES", 9, True, color=p["sub"]).pack(anchor="w", pady=(16, 6), padx=4)
        self.nearby = tk.Frame(wrap, bg=p["bg"])
        self.nearby.pack(fill="x")
        self.peers_key = None
        self.render_nearby()
        if not self.scanning:
            self.start_scan()

    def info(self, path):
        """(number of files, total bytes) of one chosen file or folder."""
        if path not in self.path_info:
            count = size = 0
            for f in ws.collect_files([path]).values():
                try:
                    size += f.stat().st_size
                    count += 1
                except OSError:
                    pass                    # deleted while we were looking
            self.path_info[path] = (count, size)
        return self.path_info[path]

    def tap_device(self, peer):
        if self.files:
            self.send_to(peer)
        else:
            self.choose_files()
            if self.picking:                # the picker is open in the background: send when it returns
                self.send_after_pick = peer
            elif self.files:                # Tk's own picker has already returned
                self.send_to(peer)

    def enable_drop(self):
        """Drag and drop needs the optional tkinterdnd2 package."""
        try:
            from tkinterdnd2 import DND_FILES, TkinterDnD
            getattr(TkinterDnD, "require", getattr(TkinterDnD, "_require", None))(self.root)
            # tkinterdnd2 only adds its methods to widgets, not to the main window
            self.root.__class__ = type("DropTk", (tk.Tk, TkinterDnD.DnDWrapper), {})
            self.root.drop_target_register(DND_FILES)
            self.root.dnd_bind("<<Drop>>", lambda e: self.set_files([Path(x) for x in self.root.tk.splitlist(e.data)]))
            return True
        except Exception:
            return False

    def offer_share_menu(self):
        """Once: offer to add "Share with slopDrop" to the file manager's right-click menu. Afterwards, quietly keep the
        launcher it uses pointing at this copy of the app (an AppImage that was moved)."""
        from . import integrate
        try:
            if integrate.refresh_launcher() or ws.load_cfg().get("share_menu_asked") or self.in_transfer:
                return
            managers = integrate.found()
            have = integrate.installed()
            if not managers or all(have[m] for m in managers):
                return
            ws.save_cfg({"share_menu_asked": True})                 # ask only once; `slopdrop integrate` does it later
            names = ", ".join(integrate.NAMES[m] for m in managers)
            if not self.ask_yes("slopDrop", f"Add \"Share with slopDrop\" to the right-click menu of {names}?\n\n"
                                                    "Then you can right-click any file or folder and send it from there."):
                return
            done = integrate.install(managers)
            self.lbl_toast("Added to the right-click menu." + (" Restart your file manager to see it." if done else ""))
        except Exception as e:                                       # never let a menu problem get in the way of the app
            ws.dbg(f"share menu: {e!r}")

    def remove_selected(self, box):
        gone = set(box.curselection())
        if gone:
            self.paths = [x for i, x in enumerate(self.paths) if i not in gone]
            self.files = ws.collect_files(self.paths)
            self.show_tab(0)

    def open_drop_window(self):
        if self.drop_proc and self.drop_proc.poll() is None:
            return
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONHOME", "PYTHONPATH")}
        env["GDK_BACKEND"] = "wayland,x11"
        try:
            proc = self.drop_proc = subprocess.Popen(
                ["/usr/bin/python3", str(Path(__file__).with_name("dropwindow.py"))],
                env=env, stdout=subprocess.PIPE, text=True)
        except OSError:
            self.lbl_toast("The drop window needs system Python with GTK.")
            return

        def work():
            for line in proc.stdout:
                paths = [Path(x) for x in json.loads(line)]
                self.root.after(0, lambda p=paths: self.set_files(p))
            if proc.wait() > 0:
                self.root.after(0, lambda: self.lbl_toast("Drop window failed. Install python3-gi and GTK 3."))
        threading.Thread(target=work, daemon=True).start()

    def choose_files(self):
        self.send_after_pick = None
        self.pick(folder=False)

    def choose_folder(self):
        self.send_after_pick = None
        self.pick(folder=True)

    def pick_cmd(self, title, folder, multiple, start=None):
        """The command for the desktop's own file/folder dialog (zenity on GNOME, kdialog on KDE), or None if there is
        neither. These look like every other app on the desktop; Tk's built-in dialogs look like 1995."""
        zenity, kdialog = shutil.which("zenity"), shutil.which("kdialog")
        kde = "KDE" in os.environ.get("XDG_CURRENT_DESKTOP", "")
        if start:                                   # open inside the nearest folder that exists
            where = Path(start)
            while not where.is_dir() and where != where.parent:
                where = where.parent
            start = str(where)
        if kdialog and (kde or not zenity):
            cmd = [kdialog, "--title", title]
            if multiple:
                cmd += ["--multiple", "--separate-output"]
            return cmd + ["--getexistingdirectory" if folder else "--getopenfilename", start or str(Path.home())]
        if zenity:
            cmd = [zenity, "--file-selection", f"--title={title}"]
            if multiple:
                cmd += ["--multiple", "--separator=\n"]
            if folder:
                cmd += ["--directory"]
            if start:
                cmd += [f"--filename={start.rstrip('/')}/"]
            return cmd
        return None

    def run_picker(self, cmd, done):
        """Run a dialog without freezing the window; done(list of chosen paths) is called here afterwards."""
        self.picking = True

        def work():
            out = ""
            try:
                out = subprocess.run(cmd, capture_output=True, text=True).stdout
            except OSError as e:
                ws.dbg(f"file picker: {e}")
            finally:
                self.post(done, [x for x in out.splitlines() if x])   # always, or the picker would stay "open" for ever
        threading.Thread(target=work, daemon=True).start()

    def pick(self, folder):
        """Use the desktop's own file picker; Tk's built-in one is the last resort."""
        if self.picking:
            return
        title = "Choose folders to send" if folder else "Choose files to send"
        cmd = self.pick_cmd(title, folder, True)
        if cmd:
            self.run_picker(cmd, self.picked)
            return
        chosen = [filedialog.askdirectory(title=title)] if folder else filedialog.askopenfilenames(title=title)
        self.picked([x for x in chosen if x])

    def picked(self, chosen):
        self.picking = False
        peer, self.send_after_pick = self.send_after_pick, None
        if chosen:
            self.set_files([Path(x) for x in chosen])
            if peer and self.files and self.tab == 0 and not self.in_transfer:
                self.send_to(peer)

    def set_files(self, paths):
        paths = list(dict.fromkeys(self.paths + paths))
        files = ws.collect_files(paths)
        if not files:
            self.lbl_toast("There are no files to send there.")
            return
        self.paths, self.files = paths, files
        self.path_info = {}
        if not self.in_transfer:        # dropped during a transfer: kept for the next one
            self.show_tab(0)

    def clear_files(self):
        self.paths, self.files, self.path_info = [], {}, {}
        self.show_tab(0)

    def lbl_toast(self, text):
        top = tk.Toplevel(self.root)
        top.title("slopDrop")
        top.configure(bg=self.p["bg"], padx=24, pady=20)
        self.lbl(top, text, 11, wrap=320).pack()
        Btn(top, self, "OK", top.destroy, "primary", height=40).pack(fill="x", pady=(14, 0))
        top.transient(self.root)

    # ---------------------------------------------------------------- nearby devices (continuous scan)
    def start_scan(self):
        self.stop_scan()
        self.scan_gen += 1
        gen = self.scan_gen
        self.scanning, self.scan_err = True, None
        self.peers.clear()
        self.peers_key = None
        self.render_nearby()

        def work():
            problem = ws.bt_problem()
            if problem:                         # say so, instead of searching and finding nothing
                self.post(self._bt_off, gen, problem)
                return
            try:
                sc = ws.ble_scanner()
                sc.start()
            except ws.ShareError as e:
                self.post(self._scan_failed, gen, str(e))
                return
            except Exception as e:
                self.post(self._scan_failed, gen, f"The Bluetooth search failed: {e}")
                return
            if gen != self.scan_gen:
                sc.stop()
                return
            self.scanner = sc
            self.post(self._poll_scan, gen)

        threading.Thread(target=work, daemon=True).start()

    def scan_again(self):
        self.bt_asked = False
        self.start_scan()

    def _bt_off(self, gen, problem):
        if gen != self.scan_gen:
            return
        message, fixable, command = problem
        help_text = message + (f"\nRun:  {command}" if command else "")
        self._scan_failed(gen, help_text)
        if getattr(self, "bt_asked", False):
            return
        self.bt_asked = True
        if not fixable:
            self.dialog("Bluetooth is needed", help_text)
        elif self.ask_yes("Bluetooth is needed", f"{message}\nTurn it on now?"):
            gen = self.scan_gen

            def turn_on():
                ws.bt_power_on()
                for _ in range(5):              # the adapter takes a moment to appear after unblocking
                    if not ws.bt_problem() or ws.bt_power_on():
                        break
                    time.sleep(0.5)
                self.post(after)

            def after():
                if gen != self.scan_gen:
                    return
                if ws.bt_problem():
                    self.dialog("Bluetooth is still off", f"Turn it on in your system settings, or run:\n\n{command}",
                                           parent=self.root)
                else:
                    self.start_scan()

            threading.Thread(target=turn_on, daemon=True).start()

    def stop_scan(self):
        self.scan_gen += 1
        self.scanning = False
        sc, self.scanner = self.scanner, None
        if sc:
            threading.Thread(target=sc.stop, daemon=True).start()

    def _scan_failed(self, gen, why):
        if gen == self.scan_gen:
            self.scanning, self.scan_err, self.peers_key = False, why, None
            self.render_nearby()

    def _poll_scan(self, gen):
        if gen != self.scan_gen or not self.scanner:
            return
        now = time.time()
        getattr(ws, "warm_caps", lambda: None)()      # keep the WiFi description fresh so a click on a device starts at once
        self.peers = {m["rid"]: (dict(name=m["name"], rid=m["rid"], mac=m["mac"], plat=m["plat"],
                                      five=m.get("five", False)), now) for m in self.scanner.peers()}
        self.render_nearby()
        self.root.after(700, self._poll_scan, gen)

    def render_nearby(self):
        fr = self.nearby
        if fr is None:
            return
        key = (tuple(sorted(self.peers)), self.scanning, self.scan_err)
        if key == self.peers_key:
            return
        self.peers_key = key
        for w in fr.winfo_children():
            w.destroy()
        p = self.p
        if self.peers:
            for peer, _ in sorted(self.peers.values(), key=lambda x: x[0]["name"]):
                name = re.sub(r" \(phone\)$", "", peer["name"])
                kind = {2: "Computer", 4: "Mac"}.get(peer.get("plat"), "Phone")
                initial = next((c.upper() for c in name if c.isalnum()), "?")
                Row(fr, self, name, kind, initial, lambda pr=peer: self.tap_device(pr)).pack(fill="x", pady=4)
            if self.scanning:
                self.lbl(fr, "Searching\u2026", 9, color=p["sub"], justify="center").pack(fill="x", pady=4)
        else:
            Radar(fr, self, 150, active=self.scanning).pack(pady=(2, 0))
            msg = self.scan_err or ("Looking for devices\u2026\nOn the other device open slopDrop and go to Receive."
                                    if self.scanning else "No devices found.")
            self.lbl(fr, msg, 10, color=p["sub"], justify="center", wrap=360).pack(fill="x", pady=(4, 10))
            if not self.scanning:
                Btn(fr, self, "Scan again", self.scan_again, "primary").pack(fill="x")

    # ---------------------------------------------------------------- sending
    def send_to(self, peer):
        if self.recv_busy:
            self.lbl_toast("Files are still arriving. Wait for them to finish, or cancel on the Receive tab.")
            return
        self.stop_scan()
        if self.rx_on:
            self.stop_recv()
        self.mode, self.tx_msg, self.in_transfer = "send", None, True
        self.seg_row.pack_forget()
        self.clear_stage()
        p = self.p
        wrap = tk.Frame(self.stage, bg=p["bg"])
        wrap.pack(fill="both", expand=True, padx=24)
        name = re.sub(r" \(phone\)$", "", peer["name"])
        self.lbl(wrap, f"Sending to {short(name, 24)}", 17, True, justify="center").pack(fill="x", pady=(30, 2))
        self.lbl(wrap, "Keep both devices close together", 10, color=p["sub"], justify="center").pack(fill="x")
        ring = Ring(wrap, self, 230)
        ring.pack(pady=26)
        status = self.lbl(wrap, "Starting\u2026", 12, justify="center", wrap=380)
        status.pack(fill="x")
        detail = self.lbl(wrap, "", 10, color=p["sub"], justify="center")
        detail.pack(fill="x", pady=(4, 0))
        btn = Btn(wrap, self, "Cancel", self.cancel_send, "soft", height=48)
        btn.pack(fill="x", pady=(26, 0))
        self.tx = {"ring": ring, "status": status, "detail": detail, "btn": btn}
        paths = list(self.paths)

        def work():
            try:
                files = ws.collect_files(paths)
                if not files:
                    raise ws.ShareError("Those files aren't there any more.")
                total = sum(f.stat().st_size for f in files.values())
                ws.do_send(peer, files, self.name, total)
            except ws.ShareError as e:
                self.post(self._message, str(e), True)
            except KeyboardInterrupt:
                self.post(self._message, "Cancelled.", False)
            except Exception as e:
                self.post(self._message, f"Something went wrong: {e}", True)
            finally:
                self.post(self._send_finished)

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def cancel_send(self):
        if self.tx.get("btn"):
            self.tx["btn"].enabled = False
            self.tx["btn"].draw()
        self.tx["status"].configure(text="Cancelling\u2026")
        self._interrupt(self.worker)

    def _show_result(self, text):
        ring, status, detail = (self.tx[k] for k in ("ring", "status", "detail"))
        ok = text.startswith("Done")
        cancelled = text.startswith("Cancelled")
        if ok:
            ring.set(state=1)
        elif not cancelled:
            ring.set(state=2)
        status.configure(text=text, fg=self.p["green"] if ok else self.p["text"] if cancelled else self.p["red"])
        detail.configure(text="")

    def _send_finished(self):
        self.worker = None
        self._show_result((self.tx_msg or ("Cancelled.", False))[0])
        btn = self.tx["btn"]
        btn.enabled = True
        btn.kind = "primary"
        btn.cmd = self.finish_transfer
        btn.set_text("Done")

    def finish_transfer(self):
        self.in_transfer = False
        self.tx = {}
        self.seg_row.pack(fill="x", pady=(4, 10), before=self.stage)
        self.show_tab(0)

    # ---------------------------------------------------------------- device name
    def name_chip(self, parent, width=230):
        return Btn(parent, self, f"\u270e   {short(self.name, 22)}", self.ask_name, "soft", height=36,
                   bg=self.p["bg"], width=width)

    def band_chip(self, parent, width=150):
        label = ws.BAND_NAMES[ws.band_pref()]
        return Btn(parent, self, f"Band: {label}", self.cycle_band, "soft", height=36, bg=self.p["bg"], width=width)

    def chips(self, parent):
        """Device name + Wi-Fi band, side by side."""
        row = tk.Frame(parent, bg=self.p["bg"])
        self.name_chip(row, 200).pack(side="left")
        self.band_chip(row).pack(side="left", padx=(8, 0))
        return row

    def cycle_band(self):
        """Auto -> 5 GHz -> 2.4 GHz. Receiving has to restart: the band is part of what we broadcast."""
        order = ws.BANDS
        nxt = order[(order.index(ws.band_pref()) + 1) % len(order)]
        ws.save_cfg({"band": nxt})
        ws.dbg(f"band setting changed to {ws.BAND_NAMES[nxt]}")
        was_on = self.rx_on
        self.show_tab(self.tab)
        if was_on:
            self.restart_recv()

    def ask_name(self):
        p = self.p
        top = tk.Toplevel(self.root)
        top.title("Device name")
        top.configure(bg=p["bg"])
        top.transient(self.root)
        top.resizable(False, False)
        body = tk.Frame(top, bg=p["bg"], padx=28, pady=24)
        body.pack()
        self.lbl(body, "Device name", 16, True, justify="center").pack(fill="x")
        self.lbl(body, "This is what other devices see (up to 16 characters). Leave it empty to use this computer's name.",
                 10, color=p["sub"], justify="center", wrap=300).pack(fill="x", pady=(4, 14))
        var = tk.StringVar(value=self.name)
        ent = tk.Entry(body, textvariable=var, font=self.font(13), bg=p["track"], fg=p["text"],
                       insertbackground=p["text"], relief="flat", bd=0, justify="center", width=24)
        ent.pack(fill="x", ipady=10)

        def save():
            top.destroy()
            self.rename(var.get().strip()[:16])

        row = tk.Frame(body, bg=p["bg"])
        row.pack(fill="x", pady=(18, 0))
        Btn(row, self, "Cancel", top.destroy, "soft", height=46).pack(side="left", fill="x", expand=True, padx=(0, 5))
        Btn(row, self, "Save", save, "primary", height=46).pack(side="left", fill="x", expand=True, padx=(5, 0))
        top.bind("<Return>", lambda e: save())
        top.update_idletasks()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - top.winfo_reqwidth()) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - top.winfo_reqheight()) // 3
        top.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        ent.focus_set()
        ent.select_range(0, "end")
        top.grab_set()

    def rename(self, new):
        ws.save_cfg({"name": new})
        self.name = ws.my_name()
        was_on = self.rx_on
        self.show_tab(self.tab)
        if was_on:
            self.restart_recv()

    def restart_recv(self):
        if not self.recv_busy:          # never cut a transfer off; the new name / band applies next time
            self.start_recv()

    # ---------------------------------------------------------------- RECEIVE tab
    def tab_recv(self):
        p = self.p
        wrap = tk.Frame(self.stage, bg=p["bg"])
        wrap.pack(fill="both", expand=True, padx=24)
        self.header(wrap, "Receive", "Click the icon to start or stop receiving.")
        self.chips(wrap).pack(anchor="w", pady=(0, 4))
        head = self.lbl(wrap, "", 18, True, justify="center")
        head.pack(fill="x", pady=(6, 0))
        box = tk.Frame(wrap, bg=p["bg"], height=270)
        box.pack(fill="x")
        box.pack_propagate(False)
        radar = Radar(box, self, 250, active=self.rx_on, on=self.rx_on, command=self.toggle_recv_click)
        radar.place(relx=0.5, rely=0.5, anchor="center")
        ring = Ring(box, self, 220)
        name = self.lbl(wrap, "", 11, color=p["sub"], justify="center")
        name.pack(fill="x", pady=(2, 12))
        c2 = Card(wrap, self, pad=16)
        c2.pack(fill="x", pady=(0, 10))
        row2 = tk.Frame(c2.inner, bg=p["card"])
        row2.pack(fill="x")
        left = tk.Frame(row2, bg=p["card"])
        left.pack(side="left", fill="x", expand=True)
        self.lbl(left, "SAVED TO", 8, True, color=p["sub"]).pack(fill="x")
        folder = self.lbl(left, short(str(self.recv_dir), 34), 10)
        folder.pack(fill="x", pady=(2, 0))
        chg = self.lbl(row2, "Change", 10, True, color=p["accent"])
        chg.configure(cursor="hand2")
        chg.pack(side="right")
        chg.bind("<Button-1>", lambda e: self.change_folder(folder))
        status = self.lbl(wrap, "", 10, color=p["sub"], justify="center", wrap=380)
        status.pack(fill="x", pady=(6, 6))
        cancelb = Btn(wrap, self, "Cancel", self.cancel_recv, "soft", height=48)
        openb = Btn(wrap, self, "Open folder", self.open_folder, "soft", height=44)
        self.r = {"radar": radar, "ring": ring, "head": head, "name": name, "status": status, "open": openb,
                  "cancel": cancelb}
        self.apply_recv()

    def apply_recv(self):
        r = self.r
        if not r:
            return
        p = self.p
        if self.recv_busy:
            r["radar"].place_forget()
            r["ring"].place(relx=0.5, rely=0.5, anchor="center")
        else:
            r["ring"].place_forget()
            r["radar"].place(relx=0.5, rely=0.5, anchor="center")
        r["radar"].on = r["radar"].active = self.rx_on
        r["head"].configure(text="Receiving\u2026" if self.recv_busy else "Receiving on" if self.rx_on else "Receiving off",
                            fg=p["accent"] if self.rx_on else p["sub"])
        r["name"].configure(text=f"Visible as \u201c{self.name}\u201d" if self.rx_on
                            else "Click the icon to let nearby devices find this computer.")
        r["status"].configure(text=self.recv_status, fg=p["red"] if self.recv_err else p["sub"])
        if self.recv_busy:
            r["cancel"].enabled = not self.rx_cancelling
            r["cancel"].draw()
            r["cancel"].pack(fill="x", pady=(4, 0))
        else:
            self.rx_cancelling = False
            r["cancel"].pack_forget()
        if self.last_folder and not self.recv_busy:
            r["open"].pack(fill="x", pady=(4, 0))
        else:
            r["open"].pack_forget()

    def cancel_recv(self):
        """Cancel the transfer being received; the sender is told (Bluetooth before the Wi-Fi link, the link itself after)."""
        if self.rx_cancelling:
            return
        self.rx_cancelling = True
        self.recv_status = "Cancelling\u2026"
        self.apply_recv()

        def work():
            if not ws.cancel_receive():          # nothing was running any more
                self.post(self._message, "Cancelled.")

        threading.Thread(target=work, daemon=True).start()

    def toggle_recv_click(self):
        if not self.recv_busy:
            self.toggle_recv(not self.rx_on)

    def toggle_recv(self, on):
        if on:
            self.start_recv()
        else:
            self.stop_recv()

    def _rx_worker(self):
        while True:
            op = self.rx_ops.get()
            try:
                op()
            except Exception as e:
                ws.dbg(f"receiver: {e!r}")

    def _rx_off(self):
        """(receiver thread) switch the running receiver off, if there is one."""
        rx, self.rx_live = self.rx_live, None
        if rx:
            rx.stop()

    def start_recv(self):
        self.stop_scan()
        self.rx_gen += 1
        gen = self.rx_gen
        self.rx_on, self.recv_busy, self.recv_err = True, False, False
        self.recv_status = "Starting Bluetooth\u2026"
        self.mode = "recv"
        self.apply_recv()

        def work():
            self._rx_off()
            if gen != self.rx_gen:
                return                  # switched off again before we got here
            try:
                ws.bt_power_on()
                problem = ws.bt_problem()
                if problem:
                    raise ws.ShareError(problem[0] + (f" Run: {problem[2]}" if problem[2] else ""))
                rx = ws.Receiver(self.name, lambda: self.recv_dir)
                rx.start()
            except ws.ShareError as e:
                self.post(self._recv_failed, gen, str(e))
                return
            except Exception as e:
                self.post(self._recv_failed, gen, f"Couldn't start: {e}")
                return
            self.rx_live = rx
            self.post(self._recv_ready, gen)

        self.rx_ops.put(work)

    def _recv_ready(self, gen):
        if gen == self.rx_gen:
            self.recv_status = "Waiting for a sender\u2026"
            self.apply_recv()

    def _recv_failed(self, gen, why):
        if gen == self.rx_gen:
            self.rx_on, self.recv_busy, self.recv_err, self.recv_status = False, False, True, why
            self.apply_recv()

    def stop_recv(self):
        self.rx_gen += 1
        self.rx_on, self.recv_busy, self.recv_err, self.recv_status = False, False, False, ""
        self.apply_recv()
        self.rx_ops.put(self._rx_off)

    def change_folder(self, folder_label):
        """Choose where received files go: the same desktop dialog as "Choose files", starting in the current folder."""
        if self.picking:
            return
        title = "Save received files in\u2026"
        cmd = self.pick_cmd(title, True, False, str(self.recv_dir))
        if cmd:
            self.run_picker(cmd, lambda chosen: self._folder_chosen(folder_label, chosen))
        else:
            d = filedialog.askdirectory(title=title, initialdir=str(self.recv_dir))
            self._folder_chosen(folder_label, [d] if d else [])

    def _folder_chosen(self, folder_label, chosen):
        self.picking = False
        if not chosen:
            return
        self.recv_dir = Path(chosen[0])
        ws.save_cfg({"dir": chosen[0]})
        try:
            folder_label.configure(text=short(str(self.recv_dir), 34))
        except tk.TclError:
            pass                                    # the screen was redrawn while the dialog was open

    def open_folder(self):
        if self.last_folder:
            try:
                subprocess.Popen(["xdg-open", self.last_folder], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                pass

    # ---------------------------------------------------------------- what the worker threads report
    def _status(self, text):
        text = re.sub(r"^(Sending|Receiving)\s+", "", re.sub(r"\s+", " ", text)).strip()
        text = (text[:1].upper() + text[1:]) if text else ""
        if self.mode == "send" and self.in_transfer:
            if text and self.tx.get("status"):
                self.tx["status"].configure(text=text, fg=self.p["text"])
        elif self.mode == "recv" and text:
            self.recv_status, self.recv_err = text, False
            self.recv_busy = text.lower().startswith("connect")
            self.apply_recv()

    def _progress(self, label, done, total, speed):
        f = done / max(total, 1)
        if self.mode == "send" and self.in_transfer and self.tx.get("ring"):
            self.tx["ring"].set(progress=f, big=f"{int(f * 100)}%", small=f"{ws.human(speed)}/s")
            self.tx["status"].configure(text="Sending\u2026", fg=self.p["text"])
            self.tx["detail"].configure(text=f"{ws.human(done)} of {ws.human(total)}")
        elif self.mode == "recv" and self.r:
            self.recv_busy = True
            self.r["ring"].set(progress=f, big=f"{int(f * 100)}%", small=f"{ws.human(speed)}/s")
            self.recv_status = f"Receiving\u2026  {ws.human(done)} of {ws.human(total)}"
            self.apply_recv()

    def _message(self, text, error=None):
        text = text.strip()
        if self.mode == "send":
            self.tx_msg = (text, bool(error))
            if text.startswith("Done") and self.tx.get("btn"):
                self._show_result(text)
                btn = self.tx["btn"]
                btn.enabled = False             # nothing left to cancel; the Wi-Fi is being put back
                btn.set_text("Finishing\u2026")
        elif text.startswith("Done"):
            self.last_done = text.splitlines()[0][len("Done. "):]
        else:
            self.recv_busy = False
            self.recv_err = text.startswith(("Failed", "Couldn't"))
            self.recv_status = text
            self.apply_recv()

    def _received(self, folder, listing):
        self.last_folder = folder
        n = len(listing)
        self.recv_busy, self.recv_err = False, False
        detail = f" ({self.last_done})" if getattr(self, "last_done", "") else ""
        self.recv_status = f"Received {n} file{'s' if n != 1 else ''}{detail}. Still listening \u2013 switch off when you're done."
        self.apply_recv()

    # ---------------------------------------------------------------- dialogs
    def _dismiss_ask(self):
        top = getattr(self, "ask_top", None)
        if top is not None:
            self.ask_top = None
            top.destroy()

    def _ask(self, question, timeout=None):
        p, q = self.p, question.strip()
        incoming = "wants to send you" in q
        title = "Incoming files" if incoming else "Continue?"
        yes, no = ("Accept", "Decline") if incoming else ("Continue", "Cancel")
        self.root.deiconify()
        self.root.lift()
        self.root.bell()
        top = tk.Toplevel(self.root)
        top.title("slopDrop")
        top.configure(bg=p["bg"])
        top.transient(self.root)
        top.resizable(False, False)
        result = [False]
        self.ask_top = top

        def finish(v):
            if not top.winfo_exists():
                return
            result[0] = v
            self.ask_top = None
            top.destroy()

        body = tk.Frame(top, bg=p["bg"], padx=28, pady=24)
        body.pack()
        icon_circle(body, self, 64, p["soft"], p["bg"], arrow("down" if incoming else "up", p["accent"])).pack()
        self.lbl(body, title, 16, True, justify="center").pack(fill="x", pady=(14, 6))
        self.lbl(body, q.replace(" Accept?", "").replace(" Continue?", ""), 10, color=p["sub"], justify="center",
                 wrap=300).pack(fill="x")
        row = tk.Frame(body, bg=p["bg"])
        row.pack(fill="x", pady=(20, 0))
        Btn(row, self, no, lambda: finish(False), "soft", height=46).pack(side="left", fill="x", expand=True, padx=(0, 5))
        Btn(row, self, yes, lambda: finish(True), "primary", height=46).pack(side="left", fill="x", expand=True, padx=(5, 0))
        top.protocol("WM_DELETE_WINDOW", lambda: finish(False))
        top.update_idletasks()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - top.winfo_reqwidth()) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - top.winfo_reqheight()) // 3
        top.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        try:
            top.grab_set()
        except tk.TclError:
            pass                            # not mapped yet: the dialog still works without being modal
        if timeout:
            top.after(int(timeout * 1000), lambda: finish(False))
        top.wait_window()
        return result[0]

    def show_details(self):
        p = self.p
        top = tk.Toplevel(self.root)
        top.title("slopDrop \u2013 details")
        top.geometry("640x400")
        top.configure(bg=p["bg"])
        box = tk.Text(top, wrap="word", bg=p["card"], fg=p["text"], relief="flat", bd=0, padx=12, pady=10,
                      font=("monospace", 9))
        box.insert("1.0", "\n".join(ws.LOG) or "Nothing has happened yet.")
        box.see("end")
        box.pack(fill="both", expand=True, padx=12, pady=(12, 6))
        row = tk.Frame(top, bg=p["bg"])
        row.pack(fill="x", padx=12, pady=(0, 12))

        def copy():
            self.root.clipboard_clear()
            self.root.clipboard_append("\n".join(ws.LOG))

        Btn(row, self, "Copy all", copy, "soft", height=38).pack(side="left", expand=True, fill="x", padx=(0, 4))
        Btn(row, self, "Close", top.destroy, "primary", height=38).pack(side="left", expand=True, fill="x", padx=(4, 0))

    # ---------------------------------------------------------------- leaving
    def close(self):
        if self.worker and self.worker.is_alive():
            if not self._ask("A transfer is in progress. Cancel it and quit? Continue?"):
                return
            self._interrupt(self.worker)
            self.worker.join(10)
        elif self.recv_busy:
            if not self._ask("Files are still arriving. Cancel and quit? Continue?"):
                return
            ws.cancel_receive()                 # the sender is told, rather than left waiting
            time.sleep(1.5)                     # ...give that message time to go out
        self.stop_scan()
        stopped = threading.Event()
        self.stop_recv()
        self.rx_ops.put(stopped.set)
        stopped.wait(15)                    # put the Bluetooth settings back before leaving
        ws.HOOKS.clear()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def run(paths=()):
    ModernApp(paths).run()
