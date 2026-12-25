# Changelog

## 17.6

- Linux: a receiver that sits still now appears and stays listed; an empty list restarts the scan.
- Linux: a refused fast broadcast falls back to the normal rate.
- Linux: the Wi-Fi channel that worked last time is tried first.

## 17.5

- Linux: the offer is sent as soon as a device is tapped, while the network may still be starting.
- Linux: remembers for a day that an adapter cannot run a second connection.
- Linux: broadcasts more often where Bluetooth supports it, and counts remembered devices as soon as they are heard.

## 17.4

- Linux to Linux: the sender starts its network when files are chosen, and the receiver probes its channel directly. Both PCs need this version.
- Linux: offers are noticed sooner.

## 17.3

- Linux: if a second Wi-Fi interface cannot start a network, the whole adapter is used instead, and Wi-Fi reconnects afterwards.
- Linux: a network that will not start gives up after 20 seconds per channel.
- Linux: fixed the normal Wi-Fi not being explicitly reconnected after this PC created the network on its only adapter.

## 17.2

- Linux: searching for the other device’s network no longer waits on a full Wi-Fi scan, and logs how long it took.
- Tests for whole PC-to-PC sessions with simulated radios.

## 17.1

- Linux: stage timings under Details.
- Added automated transfer tests in `linux/tests`.

## 17.0

- Android and Linux connection code restored to 14.5. This removes the later channel shortcut and the changed VPN handover.
- Linux: a slow handshake is retried instead of being reported as a refused connection.
- Linux: device cards and a larger progress screen.

## 16.11

- Linux: window and task bar icon.
- Linux: sending and receiving have their own page with progress and result.
- Linux: the Accept question is a screen in the app instead of a popup.

## 16.10

- Linux: larger Wi-Fi symbol on the Receive screen.

## 16.9

- Linux: Send shows its device list immediately; Receive turns on sooner.
- Linux: the Wi-Fi symbol is centred.

## 16.8

- Linux: chosen files are listed, with a remove button for each and Clear all.
- Linux: switching between Send and Receive no longer waits for Bluetooth to shut down and restart.

## 16.7

- Linux: the Qt window now uses the original layout, including Details, name and band buttons, and tap-to-send.

## 16.6

- Linux: the Qt window now follows the original design (segmented switch, cards, radar, progress ring).
- Linux: receivers are noticed sooner and a failed join retries faster.

## 16.4

- Linux: fixed the normal launch still opening the old Tk window.

## 16.3

- Linux: the installer and AppImage build now provide Qt, so files drop straight onto the app window.

## 16.2

- Linux: rewritten transfer loop. Small files are sent in batches and the receive buffer is reused; same network format.

## 16.1

- Qt window: fixed a crash when opened with files, stale device details, scanning during sends, repeated password prompts and quitting mid-transfer.

## 16.0

- Linux: new Qt window with drag and drop onto the window itself (Tk is used if PySide6 is missing).

## 15.1

- Linux to Linux: the Accept prompt no longer waits for the sender’s network to start.
- Linux: a network start attempt gives up after 12 seconds and tries the next channel.

## 15.0

### Connecting
- The sender’s Wi-Fi channel travels with the Bluetooth offer, so Android and Linux receivers can skip scanning.
- Android on a VPN: that phone creates the network, and the other phone joins while the Accept question is open.
- Linux: faster discovery of receivers; join attempts have a time limit and retry cleanly.

### Linux setup
- One-time password for a small, restricted Wi-Fi helper. App updates keep it.
- Setup prompts follow the app’s theme; `install.sh` installs missing packages.
- Temporary Wi-Fi profiles are held in memory, and leftovers are cleaned up at startup.
- Clear messages when Bluetooth is off, blocked or missing.

### Android
- The “Scan for devices” button is pinned to the bottom of the Send screen.

### Code
- Setup and dialog code moved out of the main window into `setup_ui.py`.
