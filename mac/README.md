# slopDrop for Mac

Drop files between a Mac and an Android phone or a Linux PC (same protocol as the other apps).

## Install / update (no Xcode app, no Apple Developer account, no Homebrew)
    xcode-select --install          # once: the Command Line Tools
    ./build-app.sh --install        # builds "slopDrop.app", puts it in /Applications, opens it
macOS 13 (Ventura) or newer. On first launch allow **Bluetooth**, **Location** (Apple requires it for any app that looks for
Wi-Fi networks; it is not used or stored) and **Local Network**. If Gatekeeper complains the first time, right-click the app > Open.

**Updating:** unzip the new version and run `./build-app.sh --install` again. It quits the running app, replaces
`/Applications/slopDrop.app` (no second copy) and says "Updated 14.1 -> 14.2". **Coming from "WiFi Share"?** The same command
quits and removes `WiFi Share.app` and installs slopDrop; the received files stay where they are.
The first build creates a local signing certificate ("slopDrop Local Signing"; macOS asks for your password once) so macOS
remembers the permissions across updates; if that fails the app is signed ad-hoc and macOS asks again after each update.
(Because of the new name it asks once more after this rebrand.)

## What the Mac can and can't do
| | Mac sends | Mac receives |
|---|---|---|
| Android phone | yes (phone creates the network) | yes |
| Linux PC (`slopdrop` 14.0) | yes (PC creates it) | yes |
| another Mac | no | no |

macOS has no supported way for an app to *create* a Wi-Fi network, so a Mac can only join one that the other device creates.
Two devices that can only join can't talk to each other. You can drag & drop files onto the window; received files go to
~/Downloads/slopDrop. The Mac has one Wi-Fi radio: it leaves your normal network while the files move and the app reconnects it
afterwards (by switching Wi-Fi off and on, which makes macOS rejoin your usual network).

## Troubleshooting
* "Couldn't join the temporary Wi-Fi network": allow Location for slopDrop (System Settings > Privacy & Security). macOS may also
  ask for your password / Touch ID once to let the app change Wi-Fi.
* No devices found: allow Bluetooth for slopDrop; the other device must be on Receive.

## Honest status
Written without access to a Mac, so it has never run on one. The code was type-checked with a real Swift 6 compiler against
stand-ins for Apple's frameworks, which found and fixed two compile errors (an implicit `self` in a closure in `Engine.swift`, and
view helper methods in `Views.swift` that needed `@MainActor`). The link and offer bytes the Mac code produces were run and are
identical to the Linux app's; the file-saving logic was run too. A build on a real Mac (`./build-app.sh`) is still the final test. The wire protocol is unchanged by the rebrand, so older WiFi Share builds still work.

## Changelog
* 14.2 the look, wording and behaviour are exactly as in WiFi Share 13.1. Only the name and the icon differ.
* 14.0 renamed to slopDrop: new name and icon (the package id, command, folders and installer follow the name).
* 13.1 faster start (looks for the network while you answer, quicker retries, timing in the done message).
* 13.0 first Mac version; updates in place.
