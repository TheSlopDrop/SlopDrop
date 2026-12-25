# Using slopDrop

Turn on Wi-Fi and Bluetooth on both devices and keep them close together.

## Receive
**Quick connect.** While the "accept?" question is on screen, the receiving device already starts joining the sender's
temporary Wi-Fi network, so by the time you tap Accept the connection is usually ready and the transfer starts at once.
Nothing is received until you accept, and the device leaves the network again if you decline. It happens on Android
phones (switch it on or off with the **Quick connect** chip on the Receive screen) and on a PC when joining can't disturb
its normal Wi-Fi (a spare Wi-Fi adapter, or the same channel). A PC with one adapter on another channel waits for your
tap first, because joining would cut its Wi-Fi.

1. Open slopDrop and go to **Receive**. Receiving starts by itself and stops when you go back to **Send**.
2. Keep the screen awake.
3. When a request arrives, check the sender and accept it.

Files are saved in `Downloads/slopDrop`. On Android you can pick another folder.

<!-- SCREENSHOT 2: docs/images/receive.png
![Receive screen](images/receive.png)
-->

## Send
Fastest way: open slopDrop, tap the receiving device, pick the files. Sending starts as soon as you have picked them;
accept on the other device.

You can also choose the files first:

* **Android:** in Gallery, Files or another app, use **Share > slopDrop**, then tap the device.
* **Linux:** right-click a file or folder and choose **Share with slopDrop** (or **Open with > slopDrop**, or run `slopdrop FILE...`), then click the device. The Share entry is set up once: the app offers it on first start, or run `slopdrop integrate`.
* **Any:** add files or a folder on the **Send** screen, then tap the device.

<!-- SCREENSHOT 3: docs/images/send.png
![Send screen with files selected](images/send.png)
-->

You can cancel from either side. Folders keep their subfolders; hidden files and empty folders are skipped.
Update all devices, as older versions receive folder contents without the folders.

## Drag and drop

| Where | How |
| --- | --- |
| Linux (X11) | Drop onto the slopDrop window. |
| Linux (Wayland) | Click **Drag and drop window**, then drop onto the small window. |
| Mac | Drop onto the slopDrop window. |
| Android | In split screen, drag files from another app onto slopDrop. Use **Add folder** for folders. |

<!-- SCREENSHOT 4: docs/images/drag-drop.png
![Drag and drop window](images/drag-drop.png)
-->

## Wi-Fi band
**Auto** is right for most people. Choose 2.4 GHz if 5 GHz fails to connect.

## Linux terminal commands

    slopdrop FILE...        # opens the window with these files chosen
    slopdrop send FILE...
    slopdrop receive
    slopdrop doctor      # shows what's missing
    slopdrop --version

With the AppImage, type the AppImage's file name in place of `slopdrop`.
