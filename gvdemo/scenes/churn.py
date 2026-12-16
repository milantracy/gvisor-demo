"""Scene "Sandbox churn": how fast sandboxes are created and destroyed."""

import threading
import time

from rich.console import Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from ..activity import activity
from ..hostmon import LIMIT, cpu_busy_s, cpu_capacity
from ..runsc import make_bundle, time_to_ready
from ..ui import (FRAME, GV, bar, big_number, box_title, console, fmt_ms,
                  main_width, meter, out, percentile, scene_live, title,
                  wait_to_start, with_activity)


def workers(n):
    """Return the label of a level."""
    return "1 worker" if n == 1 else f"{n} workers at once"


def run(rs, ref, args, results):
    console.clear()
    out(title("Sandbox churn",
              "How fast sandboxes are created and destroyed, as more run at "
              "once"))
    b = make_bundle(rs.workdir, "churn", "echo ready")
    levels = [int(x) for x in args.churn_levels.split(",") if x.strip()]
    ncpu = cpu_capacity()
    scale = {}  # "bar": the full bar length, once it is fixed
    rows = []  # one dict for each finished level
    # lives: (ready_at, create→ready ms, ready→destroyed ms) per sandbox.
    cur = {"level": None, "t0": 0.0, "lives": [], "stop": None}
    lock = threading.Lock()
    rules = Text("\n".join(f"• {x}" for x in (
        f"Each level runs for {args.churn_seconds:g} seconds",
        "Each worker creates a sandbox, waits until it is destroyed, then "
        "creates the next")), style="bright_white")

    def life_stats(lives, stop=None):
        """Return the count and the p50 and p95 times of a level."""
        inside = [(s, d) for ready_at, s, d in lives
                  if stop is None or ready_at <= stop]
        if not inside:
            return None
        s = [x[0] for x in inside]
        d = [x[1] for x in inside]
        return {"n": len(inside), "start": percentile(s, 50),
                "start95": percentile(s, 95), "destroy": percentile(d, 50),
                "life": percentile([a + z for a, z in inside], 50)}

    def body():
        W = main_width()
        head = Table.grid(padding=(0, 2), expand=True)
        head.add_column(no_wrap=True)
        head.add_column(ratio=1)
        head.add_column(no_wrap=True)
        with lock:
            lives = list(cur["lives"])
        secs = args.churn_seconds
        if cur["level"] is not None:
            elapsed = min(secs, time.monotonic() - cur["t0"])
            frac = elapsed / secs
            n = sum(1 for r, _, _ in lives if r <= cur["t0"] + secs)
            label = Text(workers(cur["level"]), style="bold white")
            note = f"with {workers(cur['level'])}"
            step = f"level {len(rows) + 1} / {len(levels)}"
        else:
            # Between levels, show the last level. At the end, show the best.
            done = len(rows) == len(levels)
            last = None
            if rows:
                last = max(rows, key=lambda r: r["rate"]) if done else rows[-1]
            elapsed = secs if last else 0.0
            frac = 1.0 if rows else 0.0
            n = last["ready"] if last else 0
            label = Text("Finished" if done else "Starting" if not rows
                         else workers(last["level"]), style="bold white")
            note = (f"best level: {workers(last['level'])}" if done
                    else f"with {workers(last['level'])}" if last
                    else "")
            step = f"level {len(rows)} / {len(levels)}"
        when = (f"{secs:g} seconds" if elapsed >= secs
                else f"{elapsed:.1f} seconds")
        headline = Table.grid(padding=(0, 3))
        headline.add_column()
        headline.add_column(vertical="middle")
        headline.add_row(
            big_number(f"{n:,}", f"bold {GV}"),
            Text.assemble(("sandboxes created and destroyed\n",
                           "bold bright_white"),
                          ("in ", "bold bright_white"), (when, "bold cyan"),
                          "\n", (note, "white")))
        count = Text(step, style="white")
        # Panel edges use 4 cells and column gaps use 4.
        room = W - 4 - 4 - label.cell_len - count.cell_len
        head.add_row(label, meter(frac, max(10, room), GV), count)
        progress = Panel(Group(headline, Text(""), head, Text(""), rules),
                         border_style="grey30")

        return Group(progress, chart(W))

    def nice_ceiling(x):
        """Return the first 1, 2 or 5 × 10^k at or above x.

        The peak itself is not used: a lone bar would then fill the width.
        """
        k = 1
        while True:
            for m in (1, 2, 5):
                if m * k >= x:
                    return m * k
            k *= 10

    def bar_scale(peak, live):
        """Return the full bar length.

        It is the host's CPUs divided by the CPU cost of one sandbox, from the
        first level (1 worker: more workers only add contention). Finished
        bars do not move, unless a later level is faster: then the length
        grows.
        """
        if "bar" not in scale:
            first = rows[0] if rows else live
            if not first or first["rate"] <= 0 or first["cpu"] <= 0:
                return nice_ceiling(peak)
            bound = nice_ceiling(ncpu * first["rate"] / first["cpu"])
            if not rows:
                return max(bound, nice_ceiling(peak))
            scale["bar"] = bound
        scale["bar"] = max(scale["bar"], nice_ceiling(peak))
        return scale["bar"]

    def live_row():
        """Return the running level's numbers so far, or None."""
        if cur["level"] is None:
            return None
        elapsed = min(args.churn_seconds, time.monotonic() - cur["t0"])
        if elapsed < 0.5:  # too few sandboxes for a steady rate
            return None
        with lock:
            st = life_stats(list(cur["lives"]),
                            cur["t0"] + args.churn_seconds)
        if not st:
            return None
        return {"level": cur["level"], "rate": st["n"] / elapsed,
                "start": st["start"], "destroy": st["destroy"],
                "cpu": (cpu_busy_s() - cur["b0"]) / elapsed}

    def chart(W):
        """Show one rate bar per level."""
        lw = max(len(workers(lv)) for lv in levels)
        bw = max(10, W - 4 - lw - 7 - 54 - 6)
        live = live_row()
        shown = rows + ([live] if live else [])
        peak = max((r["rate"] for r in shown), default=0)
        scale = bar_scale(peak, live)
        g = Table.grid(padding=(0, 2))
        g.add_column(width=lw, justify="right", no_wrap=True)
        g.add_column(width=bw, no_wrap=True, overflow="crop")
        g.add_column(width=7, justify="right", no_wrap=True)
        g.add_column(no_wrap=True, style="bright_white")
        for r in shown:
            best = r["rate"] == peak
            g.add_row(Text(workers(r["level"]), style="bright_white"),
                      bar(r["rate"], scale, bw,
                          GV if best else "bright_white"),
                      Text(f"{r['rate']:.0f}/s", style="bold white"),
                      Text.assemble(
                          "ready ", (fmt_ms(r["start"]), "bold cyan"),
                          " · destroyed ",
                          (f"+{fmt_ms(r['destroy'])}", "bold cyan"),
                          f" · {r['cpu']:.1f} CPUs"))
        for lv in levels[len(shown):]:
            g.add_row(Text(workers(lv), style="grey50"), Text(""),
                      Text("…", style="grey50"), "")
        lines = [g]
        if rows:
            r = max(rows, key=lambda r: r["rate"])
            lines[:0] = [Text(
                f"Peak: {r['rate']:.0f} sandboxes created and destroyed per "
                f"second with {workers(r['level'])} (≈ {r['rate'] * 60:,.0f} "
                "per minute)", style="bold white"), Text("")]
        return Panel(Group(*lines), border_style="grey30", title_align="left",
                     title=box_title("Sandboxes created and destroyed per "
                                     "second (p50 times)"),
                     subtitle=f"limited to {ncpu} CPUs" if LIMIT["cpus"] else
                     f"host has {ncpu} vCPUs", subtitle_align="right")

    def render():
        return with_activity(body())

    def level(n, idx):
        """Run n workers for args.churn_seconds and return the numbers."""
        seq = iter(range(10**6))
        with lock:
            cur.update(level=n, lives=[])
        cur["b0"] = b0 = cpu_busy_s()
        cur["t0"] = t0 = time.monotonic()
        stop = t0 + args.churn_seconds

        def worker():
            while time.monotonic() < stop:
                with lock:
                    k = next(seq)
                # Use fixed-width IDs, so no ID is a prefix of another.
                launched = time.monotonic()
                ms = time_to_ready(rs, b, f"ch{idx:02d}-{k:06d}")
                # When time_to_ready returns, the sandbox is destroyed.
                life = (time.monotonic() - launched) * 1000
                if ms:
                    with lock:
                        cur["lives"].append((launched + ms / 1000, ms,
                                             life - ms))

        threads = [threading.Thread(target=worker) for _ in range(n)]
        for t in threads:
            t.start()
        while time.monotonic() < stop:
            time.sleep(0.1)
        b1 = cpu_busy_s()  # do not count the drain after the window
        for t in threads:
            t.join()  # sandboxes that finish late do not count
        with lock:
            st = life_stats(cur["lives"], stop)
        st = st or {"n": 0, "start": 0, "start95": 0, "destroy": 0, "life": 0}
        return {"level": n, "ready": st["n"],
                "rate": st["n"] / args.churn_seconds,
                "start": st["start"], "start95": st["start95"],
                "destroy": st["destroy"], "life": st["life"],
                "cpu": (b1 - b0) / args.churn_seconds}

    wait_to_start(render)
    with scene_live(render, refresh_per_second=8) as live:
        for i, n in enumerate(levels):
            activity.note(f"level {n}: {n} workers for {args.churn_seconds:g} s")
            rows.append(level(n, i))
            cur["level"] = None
            live.update(render())
            time.sleep(1)  # let the host become stable
        FRAME.append(render())

    results["churn"] = {"seconds_per_level": args.churn_seconds,
                        "levels": rows}
