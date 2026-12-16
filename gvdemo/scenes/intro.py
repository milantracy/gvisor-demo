"""The opening page: the gVisor logo with a glare."""

import collections
import random
import time

from rich.console import Group
from rich.segment import Segment
from rich.style import Style
from rich.text import Text

from ..logo_pixels import ART
from ..ui import ANIMATE, console, out

# The wordmark is white because navy is not visible on a dark terminal.
COLOURS = {"w": "#ffffff", "n": "#262262", "g": "#fbb03b", "t": "#ffffff"}
RGB = {k: tuple(int(v[i:i + 2], 16) for i in (1, 3, 5))
       for k, v in COLOURS.items()}

# Index bits: top-left 1, top-right 2, bottom-left 4, bottom-right 8.
QUADRANTS = " ▘▝▀▖▌▞▛▗▚▐▜▄▙▟█"

# The glare is light blue, because a white glare does not show on the
# white helmet.
GLARE_S = 1.8            # seconds for one sweep
GLARE_GAP = (0.8, 2.0)   # seconds between sweeps
GLARE_W = 0.08           # half width, as a fraction of the logo
GLARE_MAX = 0.8          # how far the brightest pixel moves toward GLARE_RGB
GLARE_RGB = (196, 236, 255)
GLARE_LEAN = 0.8         # pixels to the right per pixel up

REPO = "github.com/milantracy/gvisor-demo"


def hexc(c):
    return "#%02x%02x%02x" % c


def cell(px):
    """Return (glyph, Style) for 4 pixels (TL, TR, BL, BR), each RGB or None.

    Use the background colour for the larger part. Some terminals, such as
    Terminal.app, leave a gap between rows of block glyphs.
    """
    common = [k for k, _ in collections.Counter(px).most_common(2)]
    if len(common) == 1:
        k = common[0]
        return (" ", None if k is None else Style(bgcolor=hexc(k)))

    def near(k):
        return min(common, key=lambda c: sum(
            (a - b) ** 2 for a, b in zip(k or (0, 0, 0), c or (0, 0, 0))))
    px = [k if k in common else near(k) for k in px]
    if None in common:  # an edge
        fg, bg = common[1] if common[0] is None else common[0], None
    else:  # common[0] is the larger part
        bg, fg = common
    mask = sum(bit for bit, k in zip((1, 2, 4, 8), px) if k == fg)
    return QUADRANTS[mask], Style(color=hexc(fg),
                                  bgcolor=hexc(bg) if bg else None)


class Logo:
    """Draw the largest logo that fits. glare is from 0 to 1, or None."""

    def __init__(self, glare=None):
        self.glare = glare

    def __rich_console__(self, console, options):
        for s in sorted(ART):  # finest first
            art = ART[s]
            if (len(art[0]) // 2 <= options.max_width and
                    (len(art) + 1) // 2 <= options.max_height - 8):
                break
        else:
            yield Text("gVisor", style="bold bright_white", justify="center")
            return
        w = len(art[0]) // 2 * 2
        art = [row[:w] for row in art]
        if len(art) % 2:
            art = art + ["." * w]
        h = len(art)
        span = w + h * GLARE_LEAN

        def colour(k, x, y):
            if k == ".":
                return None
            c = RGB[k]
            if self.glare is not None and k != "t":  # only the helmet
                d = abs((x + (h - y) * GLARE_LEAN) / span - self.glare)
                if d < GLARE_W:
                    f = GLARE_MAX * (1 - d / GLARE_W)
                    c = tuple(round(a + (g - a) * f)
                              for a, g in zip(c, GLARE_RGB))
            return c

        pad = Segment(" " * ((options.max_width - w // 2) // 2))
        for y in range(0, h, 2):
            top, bottom = art[y], art[y + 1]
            yield pad
            for x in range(0, w, 2):
                glyph, style = cell((colour(top[x], x, y),
                                     colour(top[x + 1], x + 1, y),
                                     colour(bottom[x], x, y + 1),
                                     colour(bottom[x + 1], x + 1, y + 1)))
                yield Segment(glyph, style)
            yield Segment.line()


class Glare:
    """Set the time of each glare sweep."""

    def __init__(self):
        self.start = time.monotonic() + random.uniform(0.5, 1.5)

    def position(self):
        """Return the glare position, or None between sweeps."""
        t = (time.monotonic() - self.start) / GLARE_S
        if t < 0:
            return None
        if t > 1:
            self.start = time.monotonic() + random.uniform(*GLARE_GAP)
            return None
        return -GLARE_W + t * (1 + 2 * GLARE_W)


def page(glare=None):
    return Group(Text(""), Logo(glare), Text(""),
                 Text("Live demo", style="bold bright_white",
                      justify="center"),
                 Text("Every number on the next pages is measured on this "
                      "machine", style="bright_white", justify="center"),
                 Text(""),
                 Text(REPO, style="grey62", justify="center"))


def run(rs, ref, args, results):
    console.clear()
    out(page())
    glare = Glare()
    ANIMATE["render"] = lambda: page(glare.position())
    ANIMATE["moving"] = lambda: glare.position() is not None
