<p align="center"><img src="linux/packaging/slopdrop.png" width="128" alt="slopDrop logo"></p>
<h1 align="center">slopDrop</h1>
<p align="center">Send files and folders between Android, Linux and Mac. No router, no internet, no cables.</p>

<div style="display: flex; gap: 10px;">
  <img src="docs/images/hero.png" width="150">
  <img src="docs/images/accept.png" width="500">
  <img src="docs/images/file_transfer.png" width="300">
</div>

<p align="center"><img src="docs/images/hero.png" width="300" alt="slopDrop on a phone and a computer"></p>


slopDrop finds nearby devices over Bluetooth, sets up a temporary Wi-Fi network between them, and moves your files over it.
The receiver accepts each transfer, and nobody types a password.

**[Download](../../releases)** (Linux) · **[Install](docs/INSTALL.md)** · **[User guide](docs/USAGE.md)** · **[Troubleshooting](docs/TROUBLESHOOTING.md)**


## Orchestrator Note

This is probably the only thing I'm gonna genuinely write here (for now at least), I don't know how to code yet "hence the orchestrator" but I was frustrated with the file sharing scene so as a sane guy would do I just slopped something and now sharing the working version with everyone. I'd be happy if it helped someone out there and if you like the idea, feel free to get your sl-- agent make it better.
Thx

## What works with what

| From \ To | Android | Linux | Mac |
| --- | --- | --- | --- |
| **Android** | Yes | Yes | Yes |
| **Linux** | Yes | Yes | Yes |
| **Mac** | Yes | Yes | No |

A Mac can join a Wi-Fi network but can't create one, so two Macs can't connect to each other (Just use airdrop bro).

## Project status

| App | State |
| --- | --- |
| Linux | Ready-made AppImage. File picking and drag and drop tested in a virtual desktop. |
| Android | Build it yourself. Folder sending and drag and drop are new and not yet compiled or tested. |
| Mac | Experimental: it has not been compiled or run yet. |

Folder transfers have not yet been tested between real devices. Please [report what you find](../../issues).


## Project layout

    linux/     Python app and AppImage build script
    android/   Kotlin app (open in Android Studio)
    mac/       Swift app
    docs/      Guides and screenshots

## Contributing and license

See [CONTRIBUTING.md](CONTRIBUTING.md).

slopDrop is free and open source software. Copyright (C) 2026 slopDrop contributors.
You can redistribute and modify it under the [GNU General Public License](LICENSE), version 3 or (at your option) any later
version. Anyone who distributes it, changed or not, must offer the source under the same license.
It comes with no warranty.
