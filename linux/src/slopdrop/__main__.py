"""Entry point:  slopdrop [gui | receive | send FILE... | doctor | btcheck]   (or: python3 -m slopdrop)"""
import os
import sys


def main():
    if len(sys.argv) == 2 and sys.argv[1] in ("--version", "-V", "version"):
        from . import __version__
        print(f"slopDrop {__version__}")
        return
    # Importing .android swaps the Bluetooth-LE / phone-capable pieces into .core (same as the old
    # `python3 slopdrop_x.py`). It must happen before core.main() builds its commands.
    from . import android  # noqa: F401
    from . import core
    if os.environ.get("APPIMAGE") and "ARGV0" in os.environ:
        sys.argv[0] = "slopdrop"
    core.main()


if __name__ == "__main__":
    main()
