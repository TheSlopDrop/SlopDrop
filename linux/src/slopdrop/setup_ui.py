"""First-run setup (missing packages, the WiFi helper) and the themed dialogs used throughout the window."""
import os
import queue
import shutil
import subprocess
import threading
import tkinter as tk
from pathlib import Path

from . import core as ws


class SetupMixin:
    """Mixed into the main window; uses its root, palette (self.p) and label helper."""

    def dialog(self, title, text, yes="OK", no=None, password=False):
        """A modal window in the app's theme. Returns True/False, or the password (None if cancelled)."""
        from .gui import Btn
        p, result = self.p, [None if password else False]
        top = tk.Toplevel(self.root)
        top.title("slopDrop")
        top.configure(bg=p["bg"])
        top.transient(self.root)
        top.resizable(False, False)
        box = tk.Frame(top, bg=p["bg"], padx=28, pady=24)
        box.pack()
        self.lbl(box, title, 16, True, justify="center", wrap=320).pack(fill="x")
        self.lbl(box, text, 10, color=p["sub"], justify="center", wrap=320).pack(fill="x", pady=(8, 14))
        entry = None
        if password:
            entry = tk.Entry(box, show="\u2022", width=26, justify="center", relief="flat", bg=p["soft"], fg=p["accent"],
                             insertbackground=p["accent"], highlightthickness=2, highlightbackground=p["soft"],
                             highlightcolor=p["accent"])
            entry.pack(fill="x", ipady=8, pady=(0, 14))

        def finish(ok):
            result[0] = (entry.get() if ok else None) if password else ok
            top.destroy()

        Btn(box, self, yes, lambda: finish(True), "primary", height=40).pack(fill="x")
        if no:
            Btn(box, self, no, lambda: finish(False), "soft", height=40).pack(fill="x", pady=(8, 0))
        top.bind("<Return>", lambda e: finish(True))
        top.bind("<Escape>", lambda e: finish(False))
        top.protocol("WM_DELETE_WINDOW", lambda: finish(False))
        try:
            top.wait_visibility()
            top.grab_set()
        except tk.TclError:
            pass
        (entry or top).focus_set()
        self.root.wait_window(top)
        return result[0]

    def ask_yes(self, title, text):
        return self.dialog(title, text, "Continue", "Not now")

    def ask_password(self, text):
        return self.dialog("Administrator password", text, "Continue", "Cancel", password=True)

    def check_system(self):
        """The Wi-Fi and Bluetooth tools can't live inside an AppImage: offer to install what's missing."""
        path = os.environ.get("PATH", "") + ":/usr/sbin:/sbin"      # iw and ip live there on some systems
        missing = [c for c in ("nmcli", "bluetoothctl", "busctl", "iw", "ip") if not shutil.which(c, path=path)]
        if not (shutil.which("zenity") or shutil.which("kdialog")):
            missing.append("zenity")
        if not missing or ws.load_cfg().get("setup_declined") == missing:
            return
        managers = {"apt-get": (["install", "-y"], ["network-manager", "bluez", "systemd", "iw", "iproute2", "dnsmasq-base", "zenity"]),
                    "dnf": (["install", "-y"], ["NetworkManager", "bluez", "systemd", "iw", "iproute", "dnsmasq", "zenity"]),
                    "pacman": (["-S", "--needed", "--noconfirm"], ["networkmanager", "bluez", "bluez-utils", "iw", "iproute2", "dnsmasq", "zenity"]),
                    "zypper": (["--non-interactive", "install"], ["NetworkManager", "bluez", "systemd", "iw", "iproute2", "dnsmasq", "zenity"])}
        for tool, (args, packages) in managers.items():
            if shutil.which(tool):
                break
        else:
            self.dialog("slopDrop setup", f"Missing on this computer: {', '.join(missing)}.\nPlease install them with your package manager.")
            return
        if not self.ask_yes("slopDrop setup", f"Missing on this computer: {', '.join(missing)}.\nInstall now?"):
            ws.save_cfg({"setup_declined": missing})          # don't ask again for the same things
            return
        self.install_packages([shutil.which(tool), *args, *packages])

    def install_packages(self, cmd):
        """Ask for the password ourselves (pkexec shows nothing without a polkit agent) and show the download."""
        manual = "sudo " + " ".join([Path(cmd[0]).name, *cmd[1:]])
        password = None
        if os.geteuid() != 0 and shutil.which("sudo"):
            for attempt in range(3):
                password = self.ask_password(("Wrong password, or this user can't use sudo. Try again:" if attempt else
                                       "Your password, to install the missing packages:"))
                if password is None:
                    return
                if subprocess.run(["sudo", "-S", "-k", "-p", "", "true"], input=password + "\n",
                                  text=True, capture_output=True).returncode == 0:
                    break
            else:
                self.dialog("slopDrop setup", f"Couldn't get permission. In a terminal, run:\n\n{manual}")
                return
            cmd = ["sudo", "-S", "-k", "-p", "", *cmd]
        elif os.geteuid() != 0:
            if not shutil.which("pkexec"):
                self.dialog("slopDrop setup", f"In a terminal, as administrator, run:\n\n{manual}")
                return
            cmd = ["pkexec", *cmd]

        win = tk.Toplevel(self.root)
        win.title("slopDrop setup")
        win.configure(bg=self.p["bg"])
        out = tk.Text(win, width=80, height=20, bg=self.p["bg"], fg=self.p["sub"], relief="flat", padx=16, pady=12,
                      highlightthickness=0)
        out.pack(fill="both", expand=True)
        out.insert("end", "Downloading and installing…\n")
        lines = queue.Queue()

        def work():
            try:
                proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        text=True, errors="replace")
                try:
                    if password is not None:
                        proc.stdin.write(password + "\n")
                    proc.stdin.close()
                except OSError:
                    pass
                for line in proc.stdout:
                    lines.put(line)
                ok = proc.wait() == 0
            except OSError as e:
                lines.put(f"{e}\n")
                ok = False
            lines.put("\nSetup finished. Restart slopDrop.\n" if ok else f"\nSetup failed. In a terminal, run:\n{manual}\n")
            lines.put(None)

        def show():                       # Tk is only touched from its own thread
            while not lines.empty():
                line = lines.get()
                if line is None:
                    return
                if win.winfo_exists():
                    out.insert("end", line)
                    out.see("end")
            self.root.after(100, show)

        threading.Thread(target=work, daemon=True).start()
        show()

    def check_admin_setup(self):
        """Ask for the password ONCE; afterwards the second WiFi connection and the firewall need none."""
        if os.geteuid() == 0 or not shutil.which("sudo") or ws.load_cfg().get("helper_declined") or ws.admin.installed():
            return
        if not self.ask_yes("slopDrop setup", "Set up slopDrop's WiFi helper?\n\nYou enter your password once. It lets "
                                   "slopDrop add its second WiFi connection and open its own firewall ports without asking again."):
            ws.save_cfg({"helper_declined": True})
            return
        password = self.ask_password("Your password:")
        if password is None:
            return
        try:
            subprocess.run(["sudo", "-S", "-k", "-p", "", "sh", "-c", ws.admin.install_script()], input=password + "\n",
                           text=True, capture_output=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            pass
        if ws.admin.installed():
            self.lbl_toast("Setup finished. No more password needed.")
        else:
            self.dialog("slopDrop setup", "Setup didn't work (wrong password, or no sudo rights). "
                                 "slopDrop will offer it again next time.")
