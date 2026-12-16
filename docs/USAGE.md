# Using slopDrop

Turn on Wi-Fi and Bluetooth on both devices and keep them close together.

## Receive
1. Open slopDrop and go to **Receive**.
2. Turn receiving on and keep the screen awake.
3. When a request arrives, check the sender and accept it.

Files are saved in `Downloads/slopDrop`. On Android you can pick another folder.

<!-- SCREENSHOT 2: docs/images/receive.png
![Receive screen](images/receive.png)
-->

## Send
1. Go to **Send** (on Mac, use the main window).
2. Add files or a folder.
3. Tap the receiving device when it appears, and accept on that device.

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

    slopdrop send FILE...
    slopdrop receive
    slopdrop doctor      # shows what's missing
    slopdrop --version

With the AppImage, type the AppImage's file name in place of `slopdrop`.
