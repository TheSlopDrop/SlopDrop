# Troubleshooting

| Problem | Try this |
| --- | --- |
| No devices found | Turn on Bluetooth on both, allow the app's permissions, and keep the other device on **Receive**. |
| "Everything was sent, but the other device didn't confirm" | Look in the receiver's download folder before deleting the originals, and check it has free space. |
| Linux: connecting after Accept is slow | The result line says "connected N s after Accept". slopDrop prepares the connection while you read the question, uses a fixed address on the phone's network (so it never waits for the phone to hand one out) and asks the phone for the network by name. If `slopdrop doctor` or the log says "fixed address didn't work", that phone uses another address range: slopDrop then asks it for an address (a few seconds slower) and does so until you restart. |
| Accepting still takes a few seconds | The connection starts when the question appears, so it is instant if you take about 3 seconds to tap. Tapping at once leaves only the rest of the join to wait for. Check that **Quick connect** is On (Receive screen). The sender shows "(x s after Accept)" when it is done. |
| An Android phone is on a VPN, a firewall app, or "block connections without a VPN" | slopDrop notices the VPN and makes that phone open the connection instead of waiting for one (if both phones are on a VPN, the receiving one does). If the receiving phone can't reach the sender it listens and tells the sender where to connect. If it still fails, pause the VPN for the transfer. |
| "Share with slopDrop" isn't in the right-click menu | Run `slopdrop integrate --status`, then restart the file manager (`nautilus -q`, `thunar -q`). Files shows it at the top only with the `python3-nautilus` package; otherwise look under **Scripts**. |
| The same phone shows up twice in the list | It disappears after a couple of seconds. Phones running older versions of slopDrop pick a new ID on every start; updating them fixes it. |
| Android asks to join a network after you accept | Normal on some phones: tap **Connect**. |
| Linux: something is missing | Run `slopdrop doctor`. |
| Drag and drop does nothing on Wayland | Use the **Drag and drop window** button, not the main window. |
| Mac can't join the network | Allow Location for slopDrop in System Settings > Privacy & Security. |
| Your Wi-Fi drops during a transfer | This can happen while the temporary network is in use. It should reconnect afterwards. |

Still stuck? [Open an issue](../../../issues) with both devices' systems, the app version and the exact message.
