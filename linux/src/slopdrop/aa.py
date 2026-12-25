"""
aa.py - anti-aliased shapes for the Tk canvas.

Tk draws ovals, arcs and polygons with hard, stair-stepped pixel edges. Here every shape is drawn SS times bigger with
Pillow and then shrunk, which smooths the edges the way a vector icon on Android or Mac is smooth.

If Pillow isn't installed every function returns None and the caller keeps drawing the old way: nothing breaks, it just
looks rougher. (The AppImage includes Pillow; install.sh tries to add it next to the app.)

Each function returns an ImageTk.PhotoImage with a transparent background. Tk deletes an image when the Python object is
garbage collected, so a widget must keep the images it is showing (the caches below are bounded and may drop old ones).
"""
import math
from functools import lru_cache

try:
    from PIL import Image, ImageDraw, ImageTk
except ImportError:                                 # Pillow (or its Tk part) isn't there: draw the old, rougher way
    Image = ImageDraw = ImageTk = None

SS = 4                                              # supersampling: draw this many times bigger, then shrink


def available():
    return Image is not None and ImageTk is not None


def _rgb(color):
    return tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))


def _new(w, h, scale=SS):
    img = Image.new("RGBA", (max(1, int(round(w * scale))), max(1, int(round(h * scale)))), (0, 0, 0, 0))
    return img, ImageDraw.Draw(img)


# BOX averages exactly the pixels that fall into each output pixel, which is what anti-aliasing means. (Lanczos, the
# usual "best" filter for photos, overshoots at hard edges and leaves a faint bright halo around the shapes.)
_BOX = getattr(getattr(Image, "Resampling", Image), "BOX", None) if Image else None


def _done(img, w, h):
    """Shrink (Pillow premultiplies alpha for RGBA, so edges don't get dark fringes) and hand it to Tk."""
    return ImageTk.PhotoImage(img.resize((max(1, int(round(w))), max(1, int(round(h)))), _BOX))


def _dot(d, x, y, r, fill):
    d.ellipse((x - r, y - r, x + r, y + r), fill=fill)


# ---------------------------------------------------------------- rounded rectangles and discs
def _ss(w, h):
    """Big shapes (cards) need less supersampling: their curved corners are small, and resizing the window redraws them."""
    area = w * h
    return SS if area <= 60000 else 3 if area <= 200000 else 2


@lru_cache(maxsize=96)
def rrect(w, h, r, fill):
    """A filled rounded rectangle (w x h pixels, corner radius r)."""
    if not available() or w < 2 or h < 2:
        return None
    s = _ss(w, h)
    img, d = _new(w, h, s)
    d.rounded_rectangle((0, 0, w * s - 1, h * s - 1), radius=min(r, w / 2, h / 2) * s, fill=_rgb(fill))
    return _done(img, w, h)


@lru_cache(maxsize=64)
def disc(d, fill):
    """A filled circle of diameter d."""
    if not available() or d < 2:
        return None
    img, dr = _new(d, d)
    dr.ellipse((0, 0, d * SS - 1, d * SS - 1), fill=_rgb(fill))
    return _done(img, d, d)


# ---------------------------------------------------------------- the phone glyph and the pulsing radar
def _phone(d, c, core, color, inside, scale):
    """A phone outline with a home bar, centred on c (all numbers in output pixels, drawn at `scale`).
    `inside` is the colour of the disc it sits on: the hollow is painted with it (not made transparent)."""
    w, h = core * 0.62, core * 1.0
    stroke = 2 * scale
    x1, y1, x2, y2 = (c - w / 2) * scale, (c - h / 2) * scale, (c + w / 2) * scale, (c + h / 2) * scale
    rad = w * 0.22 * scale
    d.rounded_rectangle((x1, y1, x2, y2), radius=rad, fill=color)
    d.rounded_rectangle((x1 + stroke, y1 + stroke, x2 - stroke, y2 - stroke), radius=max(0, rad - stroke),
                        fill=inside)
    ya = (c + h * 0.3) * scale
    xa, xb = (c - w * 0.16) * scale, (c + w * 0.16) * scale
    d.line((xa, ya, xb, ya), fill=color, width=int(stroke))
    _dot(d, xa, ya, stroke / 2, color)
    _dot(d, xb, ya, stroke / 2, color)


_FRAMES = 72                                        # the pulse repeats every 72 frames; each is drawn once and kept


@lru_cache(maxsize=600)
def _radar(size, frame, active, on, accent, bg, off, glyph, mixed):
    scale = 3
    img, d = _new(size, size, scale)
    c, core = size / 2, size * 0.15
    if active and on:
        t = frame / _FRAMES
        for f in sorted((((t + i / 3) % 1) for i in range(3)), reverse=True):
            r = core + (c - core - 2) * f
            _dot(d, c * scale, c * scale, r * scale, _rgb(mixed[int(f * 20) if f < 1 else 19]))
    _dot(d, c * scale, c * scale, core * scale, _rgb(accent if on else off))
    _phone(d, c, core, _rgb(glyph), _rgb(accent if on else off), scale)
    return _done(img, size, size)


def radar(size, t, active, on, accent, bg, off, glyph):
    """One frame of the phone icon with pulsing rings. t is 0..1 (the position in the pulse)."""
    if not available():
        return None
    # ring colours fade from the accent towards the background; 20 steps are plenty and let frames be cached
    def mix(a, b, k):
        pa, pb = _rgb(a), _rgb(b)
        return "#%02x%02x%02x" % tuple(int(pa[i] + (pb[i] - pa[i]) * k) for i in range(3))
    mixed = tuple(mix(accent, bg, 0.84 + 0.16 * (i / 20)) for i in range(20))
    return _radar(size, int(t * _FRAMES) % _FRAMES, active, on, accent, bg, off, glyph, mixed)


# ---------------------------------------------------------------- the progress ring
def _sector(d, c, r_out, r_in, a0, a1, fill, scale):
    """A filled ring segment from angle a0 to a1 (radians, clockwise from 12 o'clock), with round ends."""
    steps = max(8, int(abs(a1 - a0) * 60))
    pts_out, pts_in = [], []
    for i in range(steps + 1):
        a = a0 + (a1 - a0) * i / steps
        s, co = math.sin(a), -math.cos(a)
        pts_out.append(((c + r_out * s) * scale, (c + r_out * co) * scale))
        pts_in.append(((c + r_in * s) * scale, (c + r_in * co) * scale))
    d.polygon(pts_out + pts_in[::-1], fill=fill)
    mid, half = (r_out + r_in) / 2, (r_out - r_in) / 2
    for a in (a0, a1):
        _dot(d, (c + mid * math.sin(a)) * scale, (c - mid * math.cos(a)) * scale, half * scale, fill)


@lru_cache(maxsize=500)
def ring(size, progress_steps, state, track, color):
    """The transfer ring: a grey track, a coloured arc (progress_steps of 1000), or a full ring + tick when done."""
    if not available():
        return None
    scale = 3
    img, d = _new(size, size, scale)
    c, w = size / 2, size * 0.07
    r_mid = c - w                                   # the legacy ring's box is inset by w; its stroke is centred on it
    r_out, r_in = r_mid + w / 2, r_mid - w / 2
    _sector(d, c, r_out, r_in, 0, math.tau * 0.99999, _rgb(track), scale)
    if state in (1, 2):
        _sector(d, c, r_out, r_in, 0, math.tau * 0.99999, _rgb(color), scale)
    elif progress_steps > 3:
        _sector(d, c, r_out, r_in, 0, math.tau * progress_steps / 1000, _rgb(color), scale)
    if state == 1:                                  # the tick
        pts = [(size * .31 * scale, size * .52 * scale), (size * .45 * scale, size * .65 * scale),
               (size * .70 * scale, size * .37 * scale)]
        tw = w * 1.1 * scale
        d.line(pts, fill=_rgb(color), width=int(tw), joint="curve")
        for x, y in pts:
            _dot(d, x, y, tw / 2, _rgb(color))
    return _done(img, size, size)


# ---------------------------------------------------------------- the round icon with an arrow
@lru_cache(maxsize=16)
def arrow_icon(size, fill, color, direction):
    if not available():
        return None
    img, d = _new(size, size)
    d.ellipse((0, 0, size * SS - 1, size * SS - 1), fill=_rgb(fill))
    c, k = size / 2, size * 0.17
    sign = -1 if direction == "up" else 1
    w = 4 * SS
    shaft = [(c * SS, (c - sign * k * 1.6) * SS), (c * SS, (c + sign * k * 1.6) * SS)]
    head = [((c - k * 1.1) * SS, (c + sign * k * 0.5) * SS), (c * SS, (c + sign * k * 1.7) * SS),
            ((c + k * 1.1) * SS, (c + sign * k * 0.5) * SS)]
    for pts in (shaft, head):
        d.line(pts, fill=_rgb(color), width=w, joint="curve")
        for x, y in pts:
            _dot(d, x, y, w / 2, _rgb(color))
    return _done(img, size, size)
