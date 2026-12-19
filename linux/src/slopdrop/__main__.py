"""Entry point:  slopdrop [FILE... | gui | receive | send FILE... | doctor | btcheck]   (or: python3 -m slopdrop)"""
import os
import sys
from pathlib import Path


def main():
    if len(sys.argv) == 2 and sys.argv[1] in ("--version", "-V", "version"):
        from . import __version__
        print(f"slopDrop {__version__}")
        return
    # Importing .android swaps the Bluetooth-LE / phone-capable pieces into .core (same as the old
    # `python3 slopdrop_x.py`). It must happen before core.main() builds its commands.
    from . import android  # noqa: F401
    from . import core
    args = sys.argv[1:]
    commands = ("gui", "receive", "send", "doctor", "btcheck")
    if args and args[0] not in commands and not args[0].startswith("-") and all(os.path.exists(a) for a in args):
        try:                            # "Open with slopDrop": the window, with these files already chosen
            from . import gui
        except ImportError as e:
            sys.exit(f"The window needs Tk (sudo apt install python3-tk): {e}")
        try:
            gui.run([Path(os.path.abspath(a)) for a in args])
        except core.ShareError as e:
            sys.exit(str(e))
        return
    if os.environ.get("APPIMAGE") and "ARGV0" in os.environ:
        sys.argv[0] = "slopdrop"
    core.main()


if __name__ == "__main__":
    main()
