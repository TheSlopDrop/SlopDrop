"""
integrate.py - puts "Share with slopDrop" in the right-click menu of your file manager.

    slopdrop integrate             add it to every file manager found on this computer
    slopdrop integrate --remove    take it out again
    slopdrop integrate --status    show what is set up

Linux has no single "Share" menu that every file manager shares, so each one gets its own entry, in the way it expects:

    Files (Nautilus)     a small extension (needs the python3-nautilus package), else an entry in its "Scripts" menu
    Dolphin (KDE)        a service menu
    Nemo (Cinnamon)      an action
    PCManFM / LXQt       a file-manager action
    Thunar (Xfce)        a custom action (Thunar has to be restarted to see it)
    Caja (MATE)          an entry in its "Scripts" menu

They all start one small launcher script, so a moved AppImage only needs that one file rewritten (this happens by itself
the next time slopDrop starts). Everything is written under your home folder; nothing needs root.
"""
import glob
import os
import shlex
import shutil
import sys
from pathlib import Path
from xml.etree import ElementTree as ET

LABEL = "Share with slopDrop"
TIP = "Send to a nearby phone or computer"
ID = "slopdrop-share"


def _data():
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")


def _conf():
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def wrapper_path():
    return _data() / "slopdrop" / "slopdrop-share"


# ---------------------------------------------------------------- how to start slopDrop
def launch_command():
    """The shell command that starts this copy of slopDrop (the AppImage if that is what is running)."""
    appimage = os.environ.get("APPIMAGE")
    if appimage and Path(appimage).exists():
        return shlex.quote(appimage)
    exe = shutil.which("slopdrop")
    if exe:
        return shlex.quote(exe)
    pkg_parent = str(Path(__file__).resolve().parent.parent)          # running from a source folder
    return f"env PYTHONPATH={shlex.quote(pkg_parent)} {shlex.quote(sys.executable or 'python3')} -m slopdrop"


def wrapper_text():
    return ("#!/bin/sh\n"
            "# Written by `slopdrop integrate`: starts slopDrop with the files picked in the file manager.\n"
            f"exec {launch_command()} \"$@\"\n")


def _desktop_quote(path):
    """A program path for an Exec= line (the Desktop Entry spec wants double quotes around spaces)."""
    s = str(path)
    if any(c in s for c in '"`$\\'):
        raise ValueError(f"can't use {s} in a menu entry (it contains a special character)")
    return f'"{s}"' if any(c in s for c in " \t\n'<>~|&;*?#()") else s


# ---------------------------------------------------------------- which file managers are here
def _which_any(*names):
    return any(shutil.which(n) for n in names)


def found():
    """The file managers on this computer, by the names used below."""
    seen = {"nautilus": _which_any("nautilus"), "dolphin": _which_any("dolphin"), "nemo": _which_any("nemo"),
            "pcmanfm": _which_any("pcmanfm", "pcmanfm-qt"), "thunar": _which_any("thunar"), "caja": _which_any("caja")}
    return [n for n, ok in seen.items() if ok]


NAMES = {"nautilus": "Files (Nautilus)", "dolphin": "Dolphin", "nemo": "Nemo", "pcmanfm": "PCManFM",
         "thunar": "Thunar", "caja": "Caja"}


def _nautilus_python():
    """Is the package that lets Nautilus load Python extensions installed?"""
    patterns = ["/usr/lib/*/nautilus/extensions-*/libnautilus-python.so*", "/usr/lib*/nautilus/extensions-*/libnautilus-python.so*",
                "/usr/local/lib*/nautilus/extensions-*/libnautilus-python.so*"]
    return any(glob.glob(p) for p in patterns)


# ---------------------------------------------------------------- the entries, one per file manager
def _nautilus_extension_path():
    return _data() / "nautilus-python" / "extensions" / "slopdrop_share.py"


def _nautilus_script_path():
    return _data() / "nautilus" / "scripts" / LABEL


def _caja_script_path():
    return _conf() / "caja" / "scripts" / LABEL


def _dolphin_path():
    return _data() / "kio" / "servicemenus" / "slopdrop-share.desktop"


def _nemo_path():
    return _data() / "nemo" / "actions" / "slopdrop-share.nemo_action"


def _pcmanfm_path():
    return _data() / "file-manager" / "actions" / "slopdrop-share.desktop"


def _thunar_path():
    return _conf() / "Thunar" / "uca.xml"


def _nautilus_extension_text():
    return f'''# Written by `slopdrop integrate`: adds "{LABEL}" to the Files (Nautilus) right-click menu.
import subprocess

import gi

try:
    gi.require_version("Nautilus", "4.0")
except ValueError:
    gi.require_version("Nautilus", "3.0")
from gi.repository import GObject, Nautilus

LAUNCHER = {str(wrapper_path())!r}


class SlopDropShare(GObject.GObject, Nautilus.MenuProvider):
    def _items(self, files):
        paths = []
        for f in files:
            location = f.get_location()
            path = location.get_path() if location is not None else None      # None for things that aren't local files
            if path:
                paths.append(path)
        if not paths:
            return []
        item = Nautilus.MenuItem(name="SlopDrop::Share", label={LABEL!r}, tip={TIP!r}, icon="slopdrop")
        item.connect("activate", lambda _item: subprocess.Popen([LAUNCHER] + paths))
        return [item]

    def get_file_items(self, *args):            # Nautilus 4: (files)    Nautilus 3: (window, files)
        return self._items(args[-1])

    def get_background_items(self, *args):
        return []
'''


def _script_text():
    return f'''#!/bin/sh
# Written by `slopdrop integrate`: "{LABEL}" in the Scripts menu of Nautilus / Caja.
paths="${{NAUTILUS_SCRIPT_SELECTED_FILE_PATHS:-$CAJA_SCRIPT_SELECTED_FILE_PATHS}}"
[ -n "$paths" ] || exit 0
IFS='
'
set -f                                   # one argument per line, spaces in names kept
exec {shlex.quote(str(wrapper_path()))} $paths
'''


def _dolphin_text():
    return f'''[Desktop Entry]
Type=Service
X-KDE-ServiceTypes=KonqPopupMenu/Plugin
MimeType=all/allfiles;inode/directory;
Actions=slopdropShare;
X-KDE-Priority=TopLevel
X-KDE-StartupNotify=false

[Desktop Action slopdropShare]
Name={LABEL}
Icon=slopdrop
Exec={_desktop_quote(wrapper_path())} %F
'''


def _nemo_text():
    return f'''[Nemo Action]
Name={LABEL}
Comment={TIP}
Exec={_desktop_quote(wrapper_path())} %F
Icon-Name=slopdrop
Selection=notnone
Extensions=any;dir;
Quote=double
'''


def _pcmanfm_text():
    return f'''[Desktop Entry]
Type=Action
Name={LABEL}
Icon=slopdrop
Profiles=profile-zero;

[X-Action-Profile profile-zero]
MimeTypes=all/all;
Exec={_desktop_quote(wrapper_path())} %F
'''


def _write(path, text, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(mode)


# Thunar keeps all its custom actions in one XML file that people also edit by hand: add ours, touch nothing else.
def _thunar_add():
    path = _thunar_path()
    if path.exists():
        tree = ET.parse(path)
        root = tree.getroot()
        if not (path.with_name("uca.xml.slopdrop-backup")).exists():
            shutil.copy2(path, path.with_name("uca.xml.slopdrop-backup"))
    else:
        root = ET.Element("actions")
        tree = ET.ElementTree(root)
    for action in list(root.findall("action")):
        if action.findtext("unique-id") == ID:
            root.remove(action)                                  # replace ours (the launcher path may have changed)
    a = ET.SubElement(root, "action")
    for tag, text in (("icon", "slopdrop"), ("name", LABEL), ("unique-id", ID),
                      ("command", f"{shlex.quote(str(wrapper_path()))} %F"), ("description", TIP), ("patterns", "*")):
        ET.SubElement(a, tag).text = text
    for tag in ("directories", "audio-files", "image-files", "other-files", "text-files", "video-files"):
        ET.SubElement(a, tag)
    ET.indent(tree, space="  ") if hasattr(ET, "indent") else None
    path.parent.mkdir(parents=True, exist_ok=True)
    tree.write(path, encoding="UTF-8", xml_declaration=True)


def _thunar_remove():
    path = _thunar_path()
    if not path.exists():
        return
    try:
        tree = ET.parse(path)
    except ET.ParseError:
        return
    root = tree.getroot()
    ours = [a for a in root.findall("action") if a.findtext("unique-id") == ID]
    for a in ours:
        root.remove(a)
    if ours:
        tree.write(path, encoding="UTF-8", xml_declaration=True)


def _thunar_has():
    try:
        return any(a.findtext("unique-id") == ID for a in ET.parse(_thunar_path()).getroot().findall("action"))
    except (OSError, ET.ParseError):
        return False


# ---------------------------------------------------------------- install / remove / status
def install(managers=None):
    """Set up the entries. Returns {display name: note}. Raises ValueError if the launcher path can't be quoted."""
    managers = list(managers if managers is not None else found())
    done = {}
    _write(wrapper_path(), wrapper_text(), 0o755)
    for m in managers:
        if m == "nautilus":
            if _nautilus_python():
                _write(_nautilus_extension_path(), _nautilus_extension_text())
                _nautilus_script_path().unlink(missing_ok=True)
                done[NAMES[m]] = "right-click menu (restart Files: nautilus -q)"
            else:
                _write(_nautilus_script_path(), _script_text(), 0o755)
                done[NAMES[m]] = "under Scripts (install python3-nautilus for a top-level entry)"
        elif m == "dolphin":
            _write(_dolphin_path(), _dolphin_text(), 0o755)          # KDE only trusts service menus that are executable
            done[NAMES[m]] = "right-click menu"
        elif m == "nemo":
            _write(_nemo_path(), _nemo_text())
            done[NAMES[m]] = "right-click menu"
        elif m == "pcmanfm":
            _write(_pcmanfm_path(), _pcmanfm_text())
            done[NAMES[m]] = "right-click menu"
        elif m == "thunar":
            _thunar_add()
            done[NAMES[m]] = "right-click menu (restart Thunar: thunar -q)"
        elif m == "caja":
            _write(_caja_script_path(), _script_text(), 0o755)
            done[NAMES[m]] = "under Scripts"
    return done


def remove():
    gone = []
    for path in (_nautilus_extension_path(), _nautilus_script_path(), _caja_script_path(), _dolphin_path(), _nemo_path(),
                 _pcmanfm_path(), wrapper_path()):
        if path.exists():
            path.unlink()
            gone.append(path)
    if _thunar_has():
        _thunar_remove()
        gone.append(_thunar_path())
    try:
        wrapper_path().parent.rmdir()                  # only if nothing else is in it
    except OSError:
        pass
    return gone


def installed():
    """{file manager: is slopDrop set up in it}"""
    return {"nautilus": _nautilus_extension_path().exists() or _nautilus_script_path().exists(),
            "dolphin": _dolphin_path().exists(), "nemo": _nemo_path().exists(), "pcmanfm": _pcmanfm_path().exists(),
            "thunar": _thunar_has(), "caja": _caja_script_path().exists()}


def refresh_launcher():
    """If the AppImage moved (or was replaced) since the menus were set up, point the launcher at where it is now.
    Returns True when it had to change something. Does nothing if the menus were never set up."""
    path = wrapper_path()
    if not path.exists():
        return False
    try:
        text = wrapper_text()
    except Exception:
        return False
    if path.read_text() == text:
        return False
    _write(path, text, 0o755)
    return True


# ---------------------------------------------------------------- command line
def cli(args):
    if args and args[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    if args[:1] == ["--remove"]:
        gone = remove()
        print("Removed the slopDrop entries from your file managers." if gone else "There was nothing to remove.")
        return 0
    if args[:1] == ["--status"]:
        have, here = installed(), found()
        for name in NAMES:
            print(f"  {NAMES[name]:18} {'set up' if have[name] else 'not set up'}{'' if name in here else '  (not installed)'}")
        return 0
    if args:
        print("usage: slopdrop integrate [--remove | --status]")
        return 2
    managers = found()
    if not managers:
        print("No supported file manager was found (Files, Dolphin, Nemo, PCManFM, Thunar or Caja).")
        return 1
    try:
        done = install(managers)
    except ValueError as e:
        print(str(e))
        return 1
    for name, note in done.items():
        print(f"  {name}: {LABEL} - {note}")
    return 0
