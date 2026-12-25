"""Entry point:  slopdrop [FILE... | gui | receive | send FILE... | integrate | doctor | btcheck]   (or: python3 -m slopdrop)"""
import os
import sys
from pathlib import Path


def main():
    os.environ["PATH"] = os.environ.get("PATH", "/usr/bin:/bin") + ":/usr/sbin:/sbin"
    if len(sys.argv) == 2 and sys.argv[1] in ("--version", "-V", "version"):
        from . import __version__
        print(f"slopDrop {__version__}")
        return
    if sys.argv[1:2] == ["integrate"]:          # "Share with slopDrop" in the file manager's right-click menu
        from . import integrate
        sys.exit(integrate.cli(sys.argv[2:]))
    # Importing .android swaps the Bluetooth-LE / phone-capable pieces into .core (same as the old
    # `python3 slopdrop_x.py`). It must happen before core.main() builds its commands.
    from . import android  # noqa: F401
    from . import core
    core.sweep_profiles()                       # leftovers from a run that didn't close cleanly
    args = sys.argv[1:]
    commands = ("gui", "receive", "send", "doctor", "btcheck", "integrate")
    if args and args[0] not in commands and not args[0].startswith("-") and all(os.path.exists(a) for a in args):
        try:                            # "Open with slopDrop": the window, with these files already chosen
            android.open_window([Path(os.path.abspath(a)) for a in args])
        except core.ShareError as e:
            sys.exit(str(e))
        return
    if os.environ.get("APPIMAGE") and "ARGV0" in os.environ:
        sys.argv[0] = "slopdrop"
    core.main()


if __name__ == "__main__":
    main()
