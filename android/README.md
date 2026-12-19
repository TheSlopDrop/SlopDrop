# slopDrop for Android

Send files between phones, Linux PCs and Macs over a temporary Wi-Fi network that the apps set up by themselves.
Bluetooth finds the other device and asks "accept?"; no typing, no router, no internet.

Open this folder in Android Studio and build. `applicationId` is `com.slopdrop`.

## Install / update
* Build > Build APK(s) (or Generate Signed App Bundle / APK for a release), copy the APK to the phone, install it.
* **Updating:** a new APK installs over the old app and keeps your settings, as long as it is signed with the same key
  (see "Your own signing key") and it is newer. `versionCode` is the build time in minutes, so every build is newer.
* **Coming from "WiFi Share"?** slopDrop is a new app id, so it installs next to the old app. Uninstall WiFi Share when you
  are done; the two can still exchange files with each other.

## Using it
* Receive tab: receiving starts when you open it; keep the screen on. Send tab: tap the other device and pick files.
  "Share > slopDrop" from other apps works too.
* Swipe left/right to switch between Send and Receive. Cancel works on both sides and the other side is told.
* Wi-Fi band: Auto (tries 5 GHz first), 5 GHz or 2.4 GHz.
* Received files go to Downloads/slopDrop (or a folder you pick).

## Your own signing key (so only you can sign updates)
Android only installs a new APK over the old app if both are signed with the same key. Make your own once and keep it.

1. Create it (`keytool` comes with Android Studio / any JDK; you type the passwords):

       mkdir -p ~/.slopdrop
       keytool -genkeypair -v -keystore ~/.slopdrop/slopdrop-release.jks -storetype PKCS12 \
         -alias slopdrop -keyalg RSA -keysize 4096 -validity 36500

2. Copy `keystore.properties.example` to `~/.slopdrop/keystore.properties` and fill in the path, the two passwords and the
   alias. (`~/.wifishare/keystore.properties`, if you already made one, is still read.) It is not part of this project.
3. **Back it up** (password manager + offline copy). Lose the key and you can't update the installed app any more.
4. Build as usual. Without that file the build uses Android Studio's debug key, which differs per computer.

In Android Studio you can also use Build > Generate Signed App Bundle / APK > Choose existing, with the same .jks.
Never share the .jks or the properties file, or paste them into a chat.

## Notes for developers
The wire protocol is unchanged by the rebrand (shared key name, Wi-Fi Direct names `DIRECT-ws-…`, Bluetooth ids), so older
WiFi Share builds on other devices keep working with slopDrop.

## Changelog
* fix: a receiver that is still connecting when the sender cancels now reliably shows "The sender cancelled." instead of a failure: the sender answers a late-joining receiver with "cancelled", retries its Bluetooth cancel, and the receiver waits a few seconds for that cancel before showing any error.
* new logo: two AirDrop-style signal arcs (open at the bottom) with a big circle in the centre and a small one below it, instead of a teardrop. Same icon on Android, Mac and Linux.
* fix: the sender no longer sticks at 99% when the receiver's "got it" is lost, and a sender Cancel reaches the receiver as "The sender cancelled." (clean hang-up, Wi-Fi kept up until the receiver has read it).
* 14.2 the look, wording and behaviour are exactly as in WiFi Share 13.1. Only the name and the icon differ.
* 14.0 renamed to slopDrop: new name and icon (the package id, command, folders and installer follow the name).
* 13.1 faster start: the Bluetooth connection starts at the click, the offer no longer waits for the Wi-Fi network, a failed
  5 GHz attempt is abandoned quickly, and every "Done" message shows "ready in X s (Y s after Accept)".
* 13.0 updates in place (fixed signing key + rising versionCode); Mac support.
* earlier: Auto band tries 5 GHz first, cancel from both sides, swipe between tabs, Wi-Fi drop re-join.
