"""Rendering helpers. Scenes print through out(), so the screen can redraw."""

import contextlib
import os
import re
import select
import shutil
import signal
import sys
import termios
import time
import tty

from rich import box
from rich.console import Console, Group
from rich.live import Live
from rich.live_render import LiveRender
from rich.panel import Panel
from rich.segment import Segment, Segments
from rich.table import Table
from rich.text import Text

from .activity import activity
from .hostmon import LIMIT
from .colors import MUTED

GV = "green3"     # gVisor colour
KATA = "orange3"  # Kata colour

console = Console()
KIOSK_DELAY_S = 7  # --kiosk: seconds to show a finished scene
FRAME = []  # The screen at the end of the current scene.
# The scene heading. The live view draws it, so a resize can redraw it.
HEADER = []
_VIEW = {"live": False, "resized": False, "prompt": None}
# wait: each scene waits for Enter before it starts. --kiosk sets it off.
START = {"wait": True}
# A scene sets render() and moving() to animate while ask_next() waits.
# ask_next() uses them one time and then removes them.
ANIMATE = {}


def _fit():
    """Keep the last line for the prompt, so the scene does not scroll up."""
    console.height = max(10, shutil.get_terminal_size().lines - 1)


def _on_resize(signum, frame):
    """Redraw all of the screen, because a resize wraps the text again."""
    if _VIEW["live"]:
        _VIEW["resized"] = True  # the live view clears on its next draw
        return
    # At the prompt: draw the last frame again, cut to fit above the prompt.
    _fit()
    console.clear()
    console.print(LiveRender(Group(*FRAME), vertical_overflow="ellipsis"))
    if _VIEW["prompt"]:
        console.print(_VIEW["prompt"], end="")


def watch_resize():
    signal.signal(signal.SIGWINCH, _on_resize)


@contextlib.contextmanager
def scene_live(render, refresh_per_second=8):
    """Show the heading and body of a scene as one live view."""
    HEADER[:] = FRAME
    FRAME.clear()
    console.clear()
    _VIEW["live"] = True
    # When Live stops, it draws the full frame again, and a tall frame scrolls.
    # So the last Live draw is empty, and we draw the cut frame after it.
    stopping = []
    view = lambda: Text("") if stopping else render()  # noqa: E731
    try:
        with Live(console=console, refresh_per_second=refresh_per_second,
                  get_renderable=view, transient=True) as live:
            try:
                yield live
            finally:
                stopping.append(True)
    finally:
        _VIEW["live"] = False
        console.print(LiveRender(render(), vertical_overflow="ellipsis"))
ACTIVITY = {"mode": "auto", "width": None}  # mode: auto | side | bottom | off


def out(*renderables):
    console.print(*renderables)
    FRAME.extend(renderables)


def _layout():
    """Return (mode, side panel width)."""
    mode = ACTIVITY["mode"]
    if mode == "auto":
        mode = "side" if console.width >= 170 else "bottom"
    # The scene keeps 130 columns. The panel gets the rest, 56 to 90.
    side_w = ACTIVITY["width"] or max(56, min(90, console.width - 131))
    return mode, side_w


def main_width():
    """Return the columns for the live view of a scene."""
    mode, side_w = _layout()
    return console.width - side_w - 1 if mode == "side" else console.width


def with_activity(main, below=True):
    """Add the heading and the activity panel to main.

    below=False removes the panel if it must go below main."""
    _fit()
    if _VIEW["resized"]:
        _VIEW["resized"] = False
        console.clear()
    mode, side_w = _layout()
    width = console.width
    if mode == "off" or (mode == "bottom" and not below):
        return Group(*HEADER, main)
    if mode == "side":
        panel = activity.panel(height=max(12, console.height - 6), width=side_w)
        grid = Table.grid(padding=(0, 1))
        grid.add_column(width=width - side_w - 1)
        grid.add_column(width=side_w)
        grid.add_row(main, panel)
        return Group(*HEADER, grid)
    return Group(*HEADER, main, activity.panel(height=12, width=width))


def bar(value, vmax, width, color):
    """Make a bar of full cells. Partial blocks give a ragged end."""
    frac = 0.0 if vmax <= 0 else max(0.0, min(1.0, value / vmax))
    cells = round(frac * width) or (1 if frac > 0 else 0)
    return Text(("█" * cells).ljust(width), style=color)


def time_axis(width, t_max, marks, idle_t=None):
    """Make the time axis: ┬ at marks, ┊ at idle, and seconds below."""
    line = ["─"] * width
    col = lambda t: min(width - 1, int(t / t_max * (width - 1))) if t_max else 0
    for t in marks:
        line[col(t)] = "┬"
    if idle_t is not None:
        line[col(idle_t)] = "┊"
    axis = Text("".join(line), style="grey42")
    end = f"{t_max:.0f} s"
    labels = Text("0 s" + end.rjust(width - 3), style="bright_white")
    return axis, labels


# Braille dot bits for (column, row from top).
_DOT = ((0x01, 0x02, 0x04, 0x40), (0x08, 0x10, 0x20, 0x80))


def line_chart(points, t_max, width, height, color, fmt, marks=(),
               idle_t=None, ylab_w=9):
    """Make a braille line chart of (t, value) points, as Text rows."""
    xs, ys = 2 * width, 4 * height
    cols = [None] * xs
    for t, v in points:
        c = min(xs - 1, int(t / t_max * (xs - 1))) if t_max > 0 else 0
        cols[c] = v if cols[c] is None else max(cols[c], v)
    seen = None
    for i, v in enumerate(cols):
        seen = v if v is not None else seen
        cols[i] = seen
    vmax = max([v for v in cols if v is not None] + [0]) or 1
    cells = [[0] * width for _ in range(height)]
    prev = None
    for x, v in enumerate(cols):
        if v is None:
            continue
        # Host RAM can go below the baseline. Draw it on the zero line.
        y = max(0, min(ys - 1, round(v / vmax * (ys - 1))))
        # Connect to the previous point.
        lo, hi = (y, y) if prev is None else (min(prev, y), max(prev, y))
        for yy in range(lo, hi + 1):
            cells[height - 1 - yy // 4][x // 2] |= _DOT[x % 2][3 - yy % 4]
        prev = y
    rows = []
    for r in range(height):
        # Zero is at the bottom edge of the last row, so "0" is on the axis.
        label = fmt(vmax) if r == 0 else ""
        t = Text(label.rjust(ylab_w), style="bright_white")
        t.append("┤" if r == 0 else "│", style="grey42")
        t.append("".join(chr(0x2800 + b) if b else " " for b in cells[r]),
                 style=color)
        rows.append(t)
    axis, labels = time_axis(width, t_max, marks, idle_t)
    rows.append(Text("0".rjust(ylab_w), style="bright_white") +
                Text("└", style="grey42") + axis)
    rows.append(Text(" " * (ylab_w + 1)) + labels)
    return rows


def histogram(values, width, height, color, marks=(), bins=20,
              fill="dark_green", ends_style=MUTED, mark_style="white",
              mark_time_style="white"):
    """Make a histogram outline in braille, as Text rows.

    marks are (label, value) pairs, shown as ┴ on the axis.
    """
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1
    counts = [0] * bins
    for v in values:
        counts[min(bins - 1, int((v - lo) / span * bins))] += 1
    cmax = max(counts)
    xs, ys = 2 * width, 4 * height
    pts = [(0.0, 0)] + [((i + 0.5) / bins * (xs - 1), c)
                        for i, c in enumerate(counts)] + [(xs - 1.0, 0)]
    line = [[0] * width for _ in range(height)]
    shade = [[0] * width for _ in range(height)]

    def dot(cells, x, y):
        cells[height - 1 - y // 4][x // 2] |= _DOT[x % 2][3 - y % 4]

    prev, j = None, 0
    for x in range(xs):
        while j < len(pts) - 2 and pts[j + 1][0] < x:
            j += 1
        (x0, c0), (x1, c1) = pts[j], pts[j + 1]
        c = c0 + (c1 - c0) * ((x - x0) / (x1 - x0) if x1 > x0 else 0)
        y = round(c / cmax * (ys - 1))
        lo_y, hi_y = (y, y) if prev is None else (min(prev, y), max(prev, y))
        for yy in range(lo_y, hi_y + 1):
            dot(line, x, yy)
        for yy in range(0, lo_y):
            if x % 2 == 0 and yy % 4 == 1:
                dot(shade, x, yy)
        prev = y
    rows = []
    for r in range(height):
        t = Text(f"{cmax if r == 0 else '':>4} ", style="bright_white")
        t.append("┤" if r == 0 else "│", style="grey42")
        for cl, cs in zip(line[r], shade[r]):
            bits = cl | cs
            t.append(chr(0x2800 + bits) if bits else " ",
                     style=color if cl else fill)
        rows.append(t)
    axis = ["─"] * width
    used = [False] * width
    placed = []  # (column, name, value)
    col = lambda v: min(width - 1, int((v - lo) / span * width))
    for name, v in marks:
        axis[col(v)] = "┴"
    for name, v in marks:  # Skip labels that overlap.
        text, c = f"{name} {fmt_ms(v)}", col(v)
        c = max(0, min(c - len(text) // 2, width - len(text)))
        if not any(used[max(0, c - 1):c + len(text) + 1]):
            used[c:c + len(text)] = [True] * len(text)
            placed.append((c, name, fmt_ms(v)))
    labels = Text("      ")
    at = 0
    for c, name, value in sorted(placed):
        labels.append(" " * (c - at))
        labels.append(name, style=mark_style)
        labels.append(" ")
        labels.append(value, style=mark_time_style)
        at = c + len(name) + 1 + len(value)
    rows.append(Text("   0 ", style="bright_white") +
                Text("└" + "".join(axis), style="grey42"))
    lo_t, hi_t = fmt_ms(lo), fmt_ms(hi)
    ends = Text("      ")
    ends.append("min ", style=mark_style)
    ends.append(lo_t, style=ends_style)
    ends.append(" " * max(1, width - 8 - len(lo_t) - len(hi_t)))
    ends.append("max ", style=mark_style)
    ends.append(hi_t, style=ends_style)
    rows.append(ends)
    rows.append(labels)
    return rows


def meter(fraction, width, color, track="grey23"):
    """Make a progress track."""
    filled = round(max(0.0, min(1.0, fraction)) * width)
    return Text.assemble(("━" * filled, color), ("━" * (width - filled), track))


def tile(label, value, sub=""):
    """Make a stat tile."""
    parts = [Text(label, style=MUTED), Text(value, style="bold white")]
    if sub:
        parts.append(Text(sub, style=MUTED))
    for p in parts:
        p.no_wrap = True
        p.overflow = "ellipsis"
    return Panel(Group(*parts), border_style="grey30", padding=(0, 1))


def millicores(cores):
    """Format CPU as millicores."""
    m = cores * 1000
    if m == 0:
        return "0"
    return f"{m:.0f}" if m >= 10 else f"{m:.1f}" if m >= 0.1 else f"{m:.2f}"


def fmt_cpu(cores):
    """Format CPU as cores, or as millicores below 1 core."""
    if cores >= 1:
        return f"{cores:.1f} cores"
    return f"{millicores(cores)} millicores"


def fmt_ms(ms):
    return f"{ms / 1000:.2f} s" if ms >= 1000 else f"{ms:.0f} ms"


def fmt_spread(xs):
    """Format sample size and range, for example "n=10, 72–80 ms"."""
    lo, hi = min(xs), max(xs)
    rng = f"{lo:.0f}–{hi:.0f} ms" if hi < 1000 else f"{fmt_ms(lo)}–{fmt_ms(hi)}"
    return f"n={len(xs)}, {rng}"


def percentile(xs, p):
    xs = sorted(xs)
    k = (len(xs) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


# Large titles use DEC double-size lines: "ESC # 3" top half, "ESC # 4" bottom.
# iTerm2 shows the title two times. --title-size normal stops this.
TITLE = {"large": True}
_RAW = (("raw",),)  # An escape code with no width.


class Large:
    """One line of text at double size."""

    def __init__(self, text):
        self.text = text

    def __rich_console__(self, console, options):
        text = self.text.copy()
        text.justify = "center"
        half = options.max_width // 2
        # Pipes get normal size.
        if not TITLE["large"] or not console.is_terminal:
            yield text
            return
        if text.cell_len > half:
            # Too wide: use normal size in two rows, so the layout stays.
            # "ESC # 5" resets a row that was double size before.
            line = console.render_lines(text, options, pad=False)[0]
            for row in (line, []):
                yield Segment("\x1b#5", control=_RAW)
                yield from row
                yield Segment.line()
            return
        line = console.render_lines(text, options.update_width(half),
                                    pad=False)[0]
        for half_code in ("\x1b#3", "\x1b#4"):
            yield Segment(half_code, control=_RAW)
            yield from line
            yield Segment.line()


# Digits of 3 x 5 pixels. Each pixel is two cells wide.
_DIGITS = {
    "0": ["###", "#.#", "#.#", "#.#", "###"],
    "1": [".#.", "##.", ".#.", ".#.", "###"],
    "2": ["###", "..#", "###", "#..", "###"],
    "3": ["###", "..#", "###", "..#", "###"],
    "4": ["#.#", "#.#", "###", "..#", "..#"],
    "5": ["###", "#..", "###", "..#", "###"],
    "6": ["###", "#..", "###", "#.#", "###"],
    "7": ["###", "..#", "..#", "..#", "..#"],
    "8": ["###", "#.#", "###", "#.#", "###"],
    "9": ["###", "#.#", "###", "..#", "###"],
    ",": [".", ".", ".", "#", "#"],
}


def big_number(text, style):
    """Make a number five rows tall."""
    rows = ["  ".join("".join("██" if p == "#" else "  "
                              for p in _DIGITS[c][r]) for c in text)
            for r in range(5)]
    return Text("\n".join(rows), style=style, no_wrap=True)


KEEP_LOWER = {"systemd", "a", "an", "and", "at", "for", "in", "of", "on",
              "or", "the", "to", "with"}


def title(text, sub):
    """Make a scene heading with the resource limits below it."""
    # Do not change words that have capitals, or words in KEEP_LOWER.
    text = " ".join(word if any(c.isupper() for c in word) or
                    word in KEEP_LOWER else word[:1].upper() + word[1:]
                    for word in text.split())
    return Group(Large(Text(text, style="bold bright_white")),
                 Text(sub, style="italic bright_white", justify="center"),
                 limit_banner())


def box_title(text, style="bright_white"):
    """Return a styled panel title. A span style is necessary, because
    Panel shows the style of a Text in the border colour.
    """
    return Text.assemble((text, style))


def limit_banner():
    """Show the cgroup limit of the sandboxes."""
    if LIMIT["cgroup"]:
        parts = []
        if LIMIT["cpus"]:
            parts.append(f"{LIMIT['cpus']} CPUs")
        if LIMIT["mem_bytes"]:
            parts.append(f"{LIMIT['mem_bytes'] / 2**30:g} GiB memory")
        return Text.assemble(
            ("⚙ cgroup limit ", "bold black on yellow"),
            (f" all sandboxes share {' and '.join(parts)}", "yellow"))
    return Text.assemble(("⚙ no cgroup limit ", f"bold black on {MUTED}"),
                         (f" sandboxes may use the whole host "
                          f"({os.cpu_count()} CPUs)", MUTED))


def source_line(ref):
    return Text(f"Kata source: {ref.get('source', 'n/a')}",
                style="bright_white")


_ESCAPES = re.compile(r"\x1b(\[[0-?]*[ -/]*[@-~]|[PX^_\]][^\x07\x1b]*"
                      r"(\x07|\x1b\\)?|.)")


def read_answer(prompt):
    """Return the first typed letter in lower case.

    Return "" for Enter and "q" at the end of input. Remove escape
    sequences first, such as late terminal replies and mouse reports.
    """
    try:
        line = console.input(prompt)
    except EOFError:
        return "q"
    return _ESCAPES.sub("", line).strip().lower()[:1]


class SceneNav(Exception):
    """Leave a scene before it starts. choice is "next" or "back"."""

    def __init__(self, choice):
        super().__init__(choice)
        self.choice = choice


def wait_to_start(render=None):
    """Show the first view of a scene and wait for a key.

    Enter starts, s skips, b goes back, and q quits."""
    if not START["wait"]:
        return
    if render is not None:
        HEADER[:] = FRAME
        console.clear()
        console.print(LiveRender(render(), vertical_overflow="ellipsis"))
    prompt = ("[grey50]Enter: start this scene · [bold]s[/bold]: skip it · "
              "[bold]b[/bold]: previous scene · [bold]q[/bold]: quit[/] ")
    _VIEW["prompt"] = prompt
    try:
        answer = read_answer(prompt)
    finally:
        _VIEW["prompt"] = None
    if answer == "q":
        raise KeyboardInterrupt
    if answer in ("s", "b"):
        raise SceneNav("next" if answer == "s" else "back")


def _draw_over(renderable):
    """Draw over the screen without erasing it first.

    Live erases each line before it writes it, and large frames blink."""
    _fit()
    lines = console.render_lines(renderable, console.options, pad=True)
    lines = lines[:console.height]
    flat = []
    for k, line in enumerate(lines):
        flat += line
        if k < len(lines) - 1:
            flat.append(Segment.line())
    with console.capture() as cap:
        console.print(Segments(flat), end="")
    console.file.write("\x1b[H" + cap.get())
    console.file.flush()


def _wait_animated(render, moving, prompt, until=None):
    """Animate render() and return the key, or "" at the until time.

    Redraw fast only while moving() is true, to send less data over ssh.
    """
    tty_in = sys.stdin.isatty()
    saved = termios.tcgetattr(sys.stdin) if tty_in else None

    def frame():
        p = prompt(until - time.monotonic()) if callable(prompt) else prompt
        return Group(render(), Text.from_markup(p))

    console.clear()
    console.show_cursor(False)
    _VIEW["live"] = True
    try:
        if tty_in:
            tty.setcbreak(sys.stdin)
        drawn = 0.0
        while until is None or time.monotonic() < until:
            now = time.monotonic()
            if _VIEW["resized"]:
                _VIEW["resized"] = False
                console.clear()
                drawn = 0.0
            if moving() or now - drawn >= 1:
                _draw_over(frame())
                drawn = now
            if not tty_in:
                time.sleep(0.05)
                continue
            ready, _, _ = select.select([sys.stdin], [], [], 0.05)
            if ready:
                return sys.stdin.read(1)
        return ""
    finally:
        if tty_in:
            termios.tcsetattr(sys.stdin, termios.TCSADRAIN, saved)
        _VIEW["live"] = False
        console.show_cursor(True)
        console.clear()
        console.print(*FRAME)


def ask_next(args, last=False, upcoming=None, note="", first=False):
    """Return "next", "back", "again" or "quit".

    With --kiosk, show a countdown and then return "next".
    """
    animate = ANIMATE.pop("render", None)
    moving = ANIMATE.pop("moving", lambda: False)
    if args.kiosk and animate:
        _wait_animated(animate, moving, lambda left: (
            f"[{MUTED}]{note}Next: [bold white]{upcoming or 'finish'}[/] in "
            f"{max(0, left):.0f} s · Ctrl-C to stop[/]"),
            until=time.monotonic() + KIOSK_DELAY_S)
        return "next"
    if args.kiosk:
        end = time.monotonic() + KIOSK_DELAY_S
        with console.status("") as status:
            while (left := end - time.monotonic()) > 0:
                status.update(
                    f"[{MUTED}]{note}Next: [bold white]{upcoming or 'finish'}"
                    f"[/] in {left:.0f} s · Ctrl-C to stop[/]")
                time.sleep(min(0.2, left))
        return "next"
    nxt = "finish" if last else "next scene"
    back = "" if first else " · [bold]b[/bold]: previous scene"
    prompt = (f"[grey50]Enter: {nxt}{back} · [bold]r[/bold]: run again · "
              "[bold]q[/bold]: quit[/] ")
    if animate:
        answer = _wait_animated(animate, moving, prompt).strip().lower()
    else:
        _VIEW["prompt"] = prompt
        try:
            answer = read_answer(prompt)
        finally:
            _VIEW["prompt"] = None
    choice = {"b": "back", "r": "again", "q": "quit"}.get(answer[:1], "next")
    return "again" if first and choice == "back" else choice
