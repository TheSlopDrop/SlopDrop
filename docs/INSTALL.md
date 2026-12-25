# Installing slopDrop

Install it on both devices you want to share between.

## Linux

### AppImage (easiest)
1. Download `slopDrop-<version>-x86_64.AppImage` (for example `slopDrop-17.6-x86_64.AppImage`) from the [Releases page](../../../releases).
2. Allow it to run and open it:

       chmod +x slopDrop-17.6-x86_64.AppImage
       ./slopDrop-17.6-x86_64.AppImage

It is for 64-bit Intel and AMD computers. If it mentions FUSE, install `libfuse2` (`libfuse2t64` on Ubuntu 24.04 and later).

The app uses your system's network tools (NetworkManager, BlueZ, `iw`, `ip`) and offers to install missing ones.
Sharing with a Mac also needs `dnsmasq`. For drag and drop on Wayland, you need system Python with GTK 3:

| Distribution | Command |
| --- | --- |
| Ubuntu, Debian | `sudo apt install python3-gi gir1.2-gtk-3.0` |
| Fedora | `sudo dnf install python3-gobject gtk3` |
| Arch | `sudo pacman -S python-gobject gtk3` |

To update, replace the old file with the new one.

### From source
Needs Python 3 with Tk (`sudo apt install python3-tk`). In the `linux` folder, run `./install.sh`
(`./install.sh --remove` uninstalls). Drag and drop on X11 also needs `tkinterdnd2==0.5.0`.

## Android (10 or newer)
1. Install [Android Studio](https://developer.android.com/studio) and open the `android` folder.
2. Choose **Build > Build APK(s)**.
3. Copy the APK to your phone, open it, and allow installing from that source.
4. Grant the permissions the app asks for.

To install updates over the old app, sign every build with the same key: see [android/README.md](../android/README.md).

## Mac (macOS 13 or newer, experimental)
In Terminal, inside the `mac` folder:

    xcode-select --install
    ./build-app.sh --install

On first launch allow Bluetooth, Location and Local Network. If macOS blocks the app, right-click it and choose **Open**.
