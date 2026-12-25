"""Qt window: native drag and drop on the window itself. The transfer engine is unchanged."""
import ctypes
import os
import queue
import shutil
import subprocess
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtWidgets import (QApplication, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QMessageBox, QPushButton, QStackedWidget, QVBoxLayout,
                               QWidget)

from . import android  # noqa: F401  (plugs the Android/Mac engine into core)
from . import core as ws
from . import theme
from .warm import WARM

# Without this library Qt kills the whole program on X11; fail the import instead, so it can be reported
if os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
    try:
        ctypes.CDLL("libxcb-cursor.so.0")
    except OSError:
        raise ImportError("the libxcb-cursor0 (xcb-util-cursor) package is missing")

class Bridge(QObject):
    run = Signal(object)        # engine threads hand work to the window thread


class Window(QWidget):
    def __init__(self, paths=()):
        super().__init__()
        self.setWindowTitle("slopDrop")
        self.setAcceptDrops(True)
        self.resize(420, 720)
        self.p = theme.palette()
        self.bridge = Bridge()
        self.bridge.run.connect(lambda f: f())
        self.post = self.bridge.run.emit
        self.name, self.folder = ws.my_name(), ws.default_recv_dir()
        self.paths, self.worker, self.scanner, self.receiver, self.pending = [], None, None, None, None
        self.scan_began, self.found, self.began, self.flowing = time.time(), set(), time.time(), False
        self.ending, self.failed = None, False
        self.ops = queue.Queue()            # Bluetooth on/off, one step at a time
        threading.Thread(target=self.radio, daemon=True).start()

        def button(text, slot, layout, kind="", stretch=0):
            x = QPushButton(text, objectName=kind)
            x.setCursor(Qt.PointingHandCursor)
            x.clicked.connect(slot)
            layout.addWidget(x, stretch)
            return x

        def label(text, layout, kind="sub", align=Qt.AlignCenter):
            x = QLabel(text, objectName=kind, alignment=align, wordWrap=True)
            layout.addWidget(x)
            return x

        def card(layout):
            x = QWidget(objectName="card")
            x.setAttribute(Qt.WA_StyledBackground)
            layout.addWidget(x)
            v = QVBoxLayout(x)
            v.setContentsMargins(20, 16, 20, 16)
            return v

        def chips(layout):
            row = QHBoxLayout()
            self.names.append(button("\u270e  " + self.name, self.rename, row, "chip"))
            self.bands.append(button("Band: " + ws.BAND_NAMES[ws.band_pref()], self.cycle_band, row, "chip"))
            self.names[-1].setMinimumWidth(198)
            self.bands[-1].setMinimumWidth(148)
            row.addStretch()
            layout.addLayout(row)

        self.names, self.bands, self.tab = [], [], 0
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.stack, self.main = QStackedWidget(), QWidget()      # pages: main, transfer, incoming
        outer.addWidget(self.stack)
        root = QVBoxLayout(self.main)
        root.setContentsMargins(24, 16, 24, 20)
        root.setSpacing(8)
        top = QHBoxLayout()
        top.addWidget(QLabel("slopDrop", objectName="app"))
        top.addStretch()
        button("Details", self.details, top, "link")
        root.addLayout(top)
        self.tabs = theme.Tabs()
        root.addWidget(self.tabs)
        send, recv = QWidget(), QWidget()
        s, r = QVBoxLayout(send), QVBoxLayout(recv)
        for page in (s, r):
            page.setContentsMargins(0, 8, 0, 0)
            page.setSpacing(10)

        label("Send", s, "title", Qt.AlignLeft)
        label("Tap a device and pick files, or pick files first.", s, "sub", Qt.AlignLeft)
        chips(s)
        c = card(s)
        self.drop = label("No files selected", c, "head")
        label("Or drop files and folders here.", c)
        self.files = QListWidget(objectName="files")
        self.files.setMaximumHeight(126)
        self.files.hide()
        c.addWidget(self.files)
        self.clear = button("Clear all", lambda: self.remove(None), c, "link")
        self.clear.hide()
        row = QHBoxLayout()
        button("Choose files", lambda: self.add(QFileDialog.getOpenFileNames(self)[0]), row, "", 1)
        button("Choose a folder", lambda: self.add([QFileDialog.getExistingDirectory(self)]), row, "soft", 1)
        c.addLayout(row)
        label("NEARBY DEVICES", s, "section", Qt.AlignLeft)
        self.devices = QListWidget()
        self.devices.setItemDelegate(theme.DeviceCard(self.p, self.devices))
        self.devices.setMouseTracking(True)
        self.devices.setCursor(Qt.PointingHandCursor)
        self.devices.itemClicked.connect(lambda _: self.tapped())
        s.addWidget(self.devices, 1)
        self.radar = theme.Radar(self.p, 130, "phone")
        s.addWidget(self.radar)
        self.hint = label("Looking for devices\u2026", s)
        self.again = button("Scan again", lambda: self.ops.put(self.switch_to(0)), s)
        s.addStretch()

        chips(r)
        self.head = label("Turning on\u2026", r, "head")
        self.beacon = theme.Radar(self.p, 250)
        r.addWidget(self.beacon)
        self.where = label(f"Visible as {self.name}", r)
        c = card(r)
        row = QHBoxLayout()
        left = QVBoxLayout()
        label("SAVED TO", left, "section", Qt.AlignLeft)
        self.saved = label(str(self.folder), left, "plain", Qt.AlignLeft)
        row.addLayout(left, 1)
        button("Change", self.change_folder, row, "link")
        c.addLayout(row)
        r.addStretch()

        self.tabs.addTab(send, "Send")
        self.tabs.addTab(recv, "Receive")
        self.status = label("", root)

        def page():
            w = QWidget()
            v = QVBoxLayout(w)
            v.setContentsMargins(32, 32, 32, 24)
            v.setSpacing(12)
            v.addStretch(1)
            self.stack.addWidget(w)
            return w, v

        self.stack.addWidget(self.main)
        self.flow, v = page()
        self.t_title = label("", v, "title")
        self.bar = theme.Ring(self.p)
        v.addWidget(self.bar, 8)
        self.t_status = label("", v, "big")
        v.addStretch(2)
        self.open_btn = button("Open folder", lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.folder))), v, "soft")
        self.cancel_btn = button("Cancel", self.cancel, v, "soft")
        self.done_btn = button("Done", self.back, v)

        self.asking, v = page()
        beacon = theme.Radar(self.p, 190)
        beacon.active = True
        v.addWidget(beacon)
        self.ask_title = label("", v, "head")
        self.ask_text = label("", v)
        v.addStretch(2)
        self.yes_btn = button("Accept", lambda: self.answer(True), v)
        self.no_btn = button("Decline", lambda: self.answer(False), v, "soft")
        self.ask_timer = QTimer(self, singleShot=True, timeout=lambda: self.answer(False))

        ws.HOOKS.update(status=lambda t: self.post(lambda: self.say(t)),
                        message=lambda t: self.post(lambda: self.outcome(t)),
                        progress=lambda *a: self.post(lambda: self.progress(*a)),
                        confirm=self.confirm, dismiss=lambda: self.post(lambda: self.answer(False)),
                        received=lambda d, l: self.post(lambda: self.finished(f"Saved to {d}", "Received", True)))
        self.tabs.currentChanged.connect(lambda i: (self.ops.put(self.switch_to(i)), self.refresh()))
        self.timer = QTimer(self, timeout=self.refresh)
        self.timer.start(200)
        self.add(paths)
        self.ops.put(self.switch_to(0))
        QTimer.singleShot(300, self.admin_setup)

    # ---- Bluetooth
    def radio(self):
        while True:
            try:
                self.ops.get()()
            except Exception as e:
                text = str(e)
                self.post(lambda: self.status.setText(text))

    def switch_to(self, tab):
        """Returns at once; the Bluetooth work happens on the radio thread."""
        self.tab, self.failed = tab, False
        if tab == 1:
            self.ops.put(WARM.cancel)          # receiving needs the adapter
        if tab == 0:
            self.scan_began, self.found = time.time(), set()

        def op():
            if tab != self.tab:             # the person has already moved on
                return
            try:
                if tab == 0:
                    self.stop_receiver()
                    sc = self.scanner
                    if sc and sc.proc and sc.proc.poll() is None:
                        sc.resume()         # already running: instant
                    else:
                        sc = ws.ble_scanner()
                        sc.start()
                        self.scanner = sc
                else:
                    if self.ending:
                        self.ending.join(5)     # the old advert must be gone before a new one
                    rx = ws.Receiver(self.name, lambda: self.folder)
                    rx.start()
                    self.receiver = rx
            except Exception:
                self.failed = True
                problem = ws.bt_problem()       # only worth asking once something has failed
                if problem:
                    raise ws.ShareError(" ".join(filter(None, (problem[0], problem[2]))))
                raise
        return op

    def stop_receiver(self):
        rx, self.receiver = self.receiver, None
        if rx:
            self.ending = threading.Thread(target=rx.stop, daemon=True)
            self.ending.start()

    def stop_radio(self):
        """Before sending: no scanning or advertising while we connect."""
        if self.scanner:
            self.scanner.pause()
        self.stop_receiver()

    def refresh(self):
        scanning = self.tab == 0 and not self.failed
        self.radar.active = scanning
        self.beacon.active = self.tab == 1 and not self.failed
        self.head.setText("Ready to receive" if self.receiver else "Receiving is off" if self.failed else "Turning on\u2026")
        peers = self.scanner.peers() if self.scanner else []
        names = [p["name"] for p in peers]
        for name in set(names) - self.found:
            self.found.add(name)
            ws.dbg(f"timing: {name} listed {time.time() - self.scan_began:.1f}s after opening Send")
        for i, peer in enumerate(peers):
            item = self.devices.item(i)
            if item and item.text() == peer["name"]:
                item.setData(Qt.UserRole, peer)
        if names != [self.devices.item(i).text() for i in range(self.devices.count())]:
            chosen = self.devices.currentItem() and self.devices.currentItem().text()
            self.devices.clear()
            for peer in peers:
                item = QListWidgetItem(peer["name"])
                item.setData(Qt.UserRole, peer)
                self.devices.addItem(item)
                if peer["name"] == chosen:
                    self.devices.setCurrentItem(item)
        busy = bool(self.worker and self.worker.is_alive())
        if not busy and not self.tabs.isEnabled() and time.time() - self.seen > 90:
            self.finished(None, "Stopped")             # a receive that ended without saying so
        empty = not self.devices.count()
        self.devices.setVisible(not empty)
        self.radar.setVisible(empty)
        self.hint.setVisible(empty)
        self.hint.setText("Looking for devices\u2026" if scanning else "No devices found.")
        self.again.setVisible(empty and not scanning and not busy)

    # ---- files
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        self.tabs.setCurrentIndex(0)
        self.add([u.toLocalFile() for u in e.mimeData().urls()])
        e.acceptProposedAction()

    def add(self, paths):
        new = [p for p in map(str, paths) if p and os.path.exists(p) and p not in self.paths]
        if new:
            self.paths += new
            self.show_files()

    def remove(self, path):
        """Take one file off the list (None: all of them)."""
        self.paths = [p for p in self.paths if path is not None and p != path]
        self.show_files()

    def show_files(self):
        n = len(self.paths)
        self.drop.setText(f"{n} item{'s' if n != 1 else ''} selected" if n else "No files selected")
        self.files.clear()
        for path in self.paths:
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(10, 2, 4, 2)
            name = os.path.basename(path.rstrip("/")) or path
            size = "folder" if os.path.isdir(path) else ws.human(os.path.getsize(path)) if os.path.exists(path) else ""
            text = QLabel(f"{name}  \u00b7  {size}")
            text.setMinimumWidth(0)
            text.setToolTip(path)
            h.addWidget(text, 1)
            x = QPushButton("\u2715", objectName="remove", toolTip="Remove")
            x.setCursor(Qt.PointingHandCursor)
            x.clicked.connect(lambda _=False, p=path: QTimer.singleShot(0, lambda: self.remove(p)))
            h.addWidget(x)
            item = QListWidgetItem(self.files)
            item.setSizeHint(QSize(0, 34))
            self.files.setItemWidget(item, row)
        self.files.setVisible(bool(n))
        if n:
            WARM.start()                     # files chosen: have the network ready before anyone is tapped
        else:
            self.ops.put(WARM.cancel)
        self.clear.setVisible(n > 1)

    # ---- header actions
    def tapped(self):
        """Tapping a device sends straight away, asking for files first if there are none."""
        if not self.paths:
            self.add(QFileDialog.getOpenFileNames(self)[0])
        if self.paths and not (self.worker and self.worker.is_alive()):
            self.send()

    def rename(self):
        new, ok = QInputDialog.getText(self, "slopDrop", "Name shown to other devices:", text=self.name)
        if ok and new.strip():
            ws.save_cfg({"name": new.strip()})
            self.name = ws.my_name()
            for chip in self.names:
                chip.setText("\u270e  " + self.name)
            self.where.setText(f"Visible as {self.name}")
            self.restart_receiver()

    def cycle_band(self):
        nxt = ws.BANDS[(ws.BANDS.index(ws.band_pref()) + 1) % len(ws.BANDS)]
        ws.save_cfg({"band": nxt})
        for chip in self.bands:
            chip.setText("Band: " + ws.BAND_NAMES[nxt])
        self.restart_receiver()

    def restart_receiver(self):
        self.ops.put(self.stop_receiver)
        self.ops.put(self.switch_to(self.tab))

    def change_folder(self):
        chosen = QFileDialog.getExistingDirectory(self, "Save received files to", str(self.folder))
        if chosen:
            self.folder = Path(chosen)
            self.saved.setText(chosen)

    def details(self):
        box = QMessageBox(self)
        box.setWindowTitle("slopDrop \u2013 details")
        box.setText("Recent activity")
        box.setInformativeText("\n".join(ws.LOG[-25:]) or "Nothing has happened yet.")
        copy = box.addButton("Copy all", QMessageBox.ActionRole)
        box.addButton(QMessageBox.Close)
        box.exec()
        if box.clickedButton() is copy:
            QApplication.clipboard().setText("\n".join(ws.LOG))

    # ---- transfers
    def send(self):
        item = self.devices.currentItem()
        if not item:
            return
        peer, paths = item.data(Qt.UserRole), list(self.paths)
        self.tabs.setEnabled(False)
        self.ops.put(self.stop_radio)       # no scanning while we connect and send

        def work():
            end, ok = None, False
            try:
                files = ws.collect_files([Path(p) for p in paths])
                if not files:
                    raise ws.ShareError("Those files aren't there any more.")
                ws.do_send(peer, files, self.name, sum(f.stat().st_size for f in files.values()))
                ok = True
            except (KeyboardInterrupt, ws.Cancelled):
                end = "Cancelled."
            except Exception as e:
                end = str(e)
            finally:
                self.post(lambda: self.finished(end, "Sent" if ok else "Not sent"))
                self.ops.put(self.switch_to(0))

        self.worker = threading.Thread(target=work, daemon=True)
        self.open_transfer("Sending", f"Connecting to {peer['name']}\u2026")
        self.worker.start()

    def cancel(self):
        if self.worker and self.worker.is_alive():
            ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(self.worker.ident),
                                                       ctypes.py_object(KeyboardInterrupt))
        else:
            ws.cancel_receive()

    def open_transfer(self, title, text):
        self.began, self.flowing = time.time(), False
        self.seen = time.time()
        self.tabs.setEnabled(False)          # busy: quitting asks first, and the receiver stays on
        self.t_title.setText(title)
        self.t_status.setText(text)
        self.bar.setValue(0)
        self.cancel_btn.show()
        self.done_btn.hide()
        self.open_btn.hide()
        self.stack.setCurrentWidget(self.flow)
        if self.scanner and not self.scanner.paused:
            self.scanner.pause()             # leave the radio to the transfer

    def say(self, text):
        self.status.setText(text)
        if text:
            self.t_status.setText(text)

    def outcome(self, text):
        """A final line from the engine. A send ends when its worker does; a receive ends here."""
        self.say(text)
        sending = self.worker and self.worker.is_alive()
        if not sending and self.stack.currentWidget() is self.flow and not self.done_btn.isVisibleTo(self):
            got = text.startswith("Done")
            self.finished(text, "Received" if got else "Not received", got)

    def progress(self, what, done, total, speed):
        if self.stack.currentWidget() is not self.flow:
            self.open_transfer("Sending" if self.worker and self.worker.is_alive() else "Receiving", "")
        self.seen = time.time()
        if not self.flowing:
            self.flowing = True
            ws.dbg(f"timing: data moving {self.seen - self.began:.1f}s after {self.t_title.text().lower()} began")
        self.bar.setValue(int(100 * done / total) if total else 0)
        self.t_status.setText(f"{ws.human(done)} of {ws.human(total)}  \u00b7  {ws.human(speed)}/s")

    def finished(self, text, title="", saved=False):
        self.tabs.setEnabled(True)
        if self.scanner and self.scanner.paused and not (self.worker and self.worker.is_alive()):
            self.scanner.resume()
        if self.stack.currentWidget() is self.flow:
            ws.dbg(f"timing: {(title or 'finished').lower()} after {time.time() - self.began:.1f}s")
            self.t_title.setText(title or "Finished")
            if text:
                self.t_status.setText(text)
            if saved:
                self.bar.setValue(100)
            self.cancel_btn.hide()
            self.open_btn.setVisible(saved)
            self.done_btn.show()

    def back(self):
        self.stack.setCurrentWidget(self.main)
        if self.paths and self.tab == 0:
            WARM.start()                     # ready for the next send too

    # ---- questions
    def confirm(self, question, default=True, timeout=60):
        reply, done = [False], threading.Event()

        def ask():
            incoming = "wants to send" in question
            self.pending = (reply, done, incoming, self.stack.currentWidget())
            self.ask_title.setText("Incoming files" if incoming else "slopDrop")
            self.ask_text.setText(question.strip())
            self.yes_btn.setText("Accept" if incoming else "Continue")
            self.no_btn.setText("Decline" if incoming else "Cancel")
            self.stack.setCurrentWidget(self.asking)
            self.ask_timer.start(ws.ACCEPT_TIMEOUT * 1000)
            self.showNormal()
            self.raise_()
            self.activateWindow()
            QApplication.alert(self)

        self.post(ask)
        done.wait()
        return reply[0]

    def answer(self, ok):
        if not self.pending:
            return
        (reply, done, incoming, before), self.pending = self.pending, None
        self.ask_timer.stop()
        reply[0] = ok
        if ok and incoming:
            self.open_transfer("Receiving", "Connecting\u2026")
        else:
            self.stack.setCurrentWidget(before)
        done.set()

    def admin_setup(self):
        """One password, once, for the restricted WiFi helper."""
        if os.geteuid() == 0 or not shutil.which("sudo") or ws.load_cfg().get("helper_declined") or ws.admin.installed():
            return
        password, ok = QInputDialog.getText(self, "slopDrop setup", "Enter your password once to set up WiFi sharing.\n"
                                            "Updates won't ask again.", QLineEdit.Password)
        if not ok:
            ws.save_cfg({"helper_declined": True})
        else:
            subprocess.run(["sudo", "-S", "-k", "-p", "", "sh", "-c", ws.admin.install_script()],
                           input=password + "\n", text=True, capture_output=True)
            self.status.setText("Setup finished." if ws.admin.installed() else "Setup didn't work. Reopen to try again.")

    def closeEvent(self, e):
        if not self.tabs.isEnabled():
            if QMessageBox.question(self, "slopDrop", "Cancel the transfer and quit?") != QMessageBox.Yes:
                e.ignore()
                return
            self.answer(False)
            self.cancel()
            end = time.time() + 5
            while self.worker and self.worker.is_alive() and time.time() < end:
                QApplication.processEvents()        # the worker may still need the window thread
                time.sleep(0.02)
        ws.cancel_receive()
        WARM.cancel()                       # give the normal WiFi back
        self.tab = -1                       # queued Bluetooth steps do nothing from now on
        for thing in (self.scanner, self.receiver):
            if thing:
                thing.stop()
        ws.HOOKS.clear()
        e.accept()


def install_launcher():
    """AppImage only: desktops such as GNOME take the task bar icon from a menu entry, so make sure there is one."""
    image = os.environ.get("APPIMAGE")
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    entry = data / "applications" / "slopdrop.desktop"
    if not image or entry.exists():
        return
    try:
        for size in (48, 128, 256):
            target = data / "icons/hicolor" / f"{size}x{size}" / "apps/slopdrop.png"
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(Path(__file__).with_name("assets") / f"icon-{size}.png", target)
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.write_text(f'[Desktop Entry]\nType=Application\nName=slopDrop\nExec="{image}" %F\nIcon=slopdrop\n'
                         "StartupWMClass=slopdrop\nCategories=Network;FileTransfer;\n")
    except OSError as e:
        ws.dbg(f"could not add the menu entry: {e}")


def run(paths=()):
    install_launcher()
    app = QApplication.instance() or QApplication([])
    app.setStyleSheet(theme.style(theme.palette()))     # window and dialogs
    app.setApplicationName("slopDrop")
    app.setDesktopFileName("slopdrop")                  # Wayland takes the dock icon from slopdrop.desktop
    icon = QIcon()
    for size in (16, 32, 48, 64, 128, 256):
        icon.addFile(str(Path(__file__).with_name("assets") / f"icon-{size}.png"))
    app.setWindowIcon(icon)
    window = Window(paths)
    window.show()
    app.exec()
