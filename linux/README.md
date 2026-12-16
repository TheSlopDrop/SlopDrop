# slopDrop for Linux

Drop files to nearby phones, other Linux PCs and Macs over Wi-Fi. Bluetooth finds the other device and asks "accept?";
the temporary Wi-Fi network is set up by the apps, nobody types a password.

One command: `slopdrop` (window), `slopdrop receive`, `slopdrop send FILE...`, `slopdrop doctor`, `slopdrop --version`.

    src/slopdrop/core.py      the engine: Wi-Fi hotspot, Bluetooth, transfer, CLI
    src/slopdrop/android.py   Bluetooth LE + phone/Mac support (patches core on import)
    src/slopdrop/gui.py       the window
    src/slopdrop/__main__.py  entry point

## Download and run
Get `slopDrop-x86_64.AppImage` from the Releases page, then allow it to run (file Properties, or `chmod +x`) and open it.
Drag and drop is included. If Wi-Fi or Bluetooth tools are missing, the app offers to install them.

## Install from source / update
    sudo apt install python3-tk      # once
    ./install.sh

Run the same command for every new version: it replaces the old copy in place (no second install), keeps your settings and
says "Updated 14.1 -> 14.2". If the app is open it offers to close it first.
**Coming from "WiFi Share"?** `./install.sh` replaces it: the old command, menu entry and files are removed and your settings
(~/.config/wifishare) are carried over to ~/.config/slopdrop.

AppImage instead (needs internet once):  `./build-appimage.sh`  ->  `slopDrop-x86_64.AppImage`
(on Ubuntu 22.04+ `sudo apt install libfuse2`). To update an AppImage, replace the file.

## What is not bundled
NetworkManager (`nmcli`), BlueZ (`bluetoothctl`, `busctl`), `iw`, `ip` and `pkexec` or `sudo`. `slopdrop doctor` shows what is
missing. Macs need `dnsmasq-base` on the PC (installed by default on Ubuntu/Fedora desktops) because the PC creates the
network for them.

## Settings
~/.config/slopdrop/config.json. The Wi-Fi band chip (Auto / 5 GHz / 2.4 GHz) sets what this PC tells the other device it can
use: Auto = what the radio reports, 5 GHz = always claim 5 GHz (use it if Details says "5 GHz usable: False" on a PC that has
it), 2.4 GHz = never. Received files go to ~/Downloads/slopDrop.

## Macs
Macs appear as "Mac". A Mac can only JOIN a Wi-Fi network, so this PC creates it; your own Wi-Fi may disconnect briefly (you
are asked first).

## Notes for developers
The wire protocol is unchanged by the rebrand (shared key name, Wi-Fi Direct names `DIRECT-ws-…`, Bluetooth ids), so older
WiFi Share builds on other devices keep working with slopDrop.

## Changelog
* 14.5 Wayland: a native drag and drop window (needs system python3-gi and GTK 3). The main window runs through XWayland.
* 14.4 drag and drop fixed (tkinterdnd2 pinned to 0.5.0), desktop file picker.
* 14.3 folder sending with subfolders, drag and drop (AppImage), better file list, setup prompt for missing tools.
* 14.2 the look, wording and behaviour are exactly as in WiFi Share 13.1. Only the name and the icon differ.
* 14.0 renamed to slopDrop: new name and icon (the package id, command, folders and installer follow the name).
* 13.1 faster start (Bluetooth connects at the click, hardware check cached, offers noticed in ~0.3 s, timing shown in "Done").
* 13.0 updates in place; Mac support.
* earlier: Wi-Fi band chip, cancel from both sides, one app from the three old scripts.
