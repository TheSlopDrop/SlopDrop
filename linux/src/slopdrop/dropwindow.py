"""Native Wayland drop target. Runs under the system Python (GTK), because Tk is X11 only.
Prints one JSON list of dropped paths per line."""
import json

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, Gtk  # noqa: E402


def dropped(_w, _ctx, _x, _y, data, _info, _time):
    paths = [Gio.File.new_for_uri(u).get_path() for u in data.get_uris()]
    paths = [p for p in paths if p]
    if paths:
        print(json.dumps(paths), flush=True)
        label.set_text(f"Added {len(paths)}. Drop more, or close this window.")


window = Gtk.Window(title="slopDrop: drop here")
window.set_default_size(360, 260)
window.set_keep_above(True)
label = Gtk.Label(label="Drop files or folders here")
window.add(label)
window.drag_dest_set(Gtk.DestDefaults.ALL, [], Gdk.DragAction.COPY)
window.drag_dest_add_uri_targets()
window.connect("drag-data-received", dropped)
window.connect("destroy", Gtk.main_quit)
window.show_all()
Gtk.main()
