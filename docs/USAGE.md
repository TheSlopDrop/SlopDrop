# Using slopDrop

Turn on Wi-Fi and Bluetooth on both devices and keep them close together.

## Receive
1. Open slopDrop and go to **Receive**. Receiving starts by itself and stops when you go back to **Send**.
2. Keep the screen awake.
3. When a request arrives, check the sender and accept it.

Files are saved in `Downloads/slopDrop`. On Android you can pick another folder.



<img src="images/accept.png" alt="Receive screen" width="500">
<img src="images/hero_receive.png" alt="Receive screen" width="300">


## Send
Fastest way: open slopDrop, tap the receiving device, pick the files. Sending starts as soon as you have picked them;
accept on the other device.

You can also choose the files first:

* **Android:** in Gallery, Files or another app, use **Share > slopDrop**, then tap the device.
* **Linux:** use **Open with > slopDrop**, or run `slopdrop FILE...`, then click the device.
* **Any:** add files or a folder on the **Send** screen, then tap the device.


<img src="images/hero_sending.png" alt="Send screen with files selected" width="300">


You can cancel from either side. Folders keep their subfolders; hidden files and empty folders are skipped.
Update all devices, as older versions receive folder contents without the folders.

## Drag and drop

| Where | How |
| --- | --- |
| Linux (X11) | Drop onto the slopDrop window. |
| Linux (Wayland) | Click **Drag and drop window**, then drop onto the small window. |
| Mac | Drop onto the slopDrop window. |
| Android | In split screen, drag files from another app onto slopDrop. Use **Add folder** for folders. |


<img src="images/drag_and_drop.png" alt="Drag and drop window" width="500">

## Wi-Fi band
**Auto** is right for most people. Choose 2.4 GHz if 5 GHz fails to connect.

## Linux terminal commands

    slopdrop FILE...        # opens the window with these files chosen
    slopdrop send FILE...
    slopdrop receive
    slopdrop doctor      # shows what's missing
    slopdrop --version

With the AppImage, type the AppImage's file name in place of `slopdrop`.
