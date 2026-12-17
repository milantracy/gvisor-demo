"""Scene `startup`: time from `runsc run` to the app's first output line."""

import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from rich.console import Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from ..colors import BOX, HIST, HIST_FILL, MUTED
from ..runsc import make_bundle, time_to_ready
from ..ui import (FRAME, GV, KATA, bar, console, fmt_ms, histogram, main_width,
                  out, percentile, scene_live, source_line, title,
                  wait_to_start, with_activity)


TIME = "bold cyan"
LABEL = "white"
STARTING = "starting"
RUNS = 200  # sandboxes started one after another
BURST = 200  # sandboxes started at once


def state_of(x):
    """Return the state of a sandbox entry."""
    if x is None:
        return "waiting"
    if x is STARTING:
        return "starting"
    return "failed" if x is False else "ready"




def kata_startup_ms(kref):
    """Return the Kata startup reference, or None."""
    return kref.get("value_ms")


def run(rs, ref, args, results):
    console.clear()
    out(title("Startup latency",
              "Measured from starting a sandbox until it is ready"))
    b = make_bundle(rs.workdir, "startup", "echo ready")
    kref = ref.get("startup", {})

    # Per sandbox: None, STARTING, the time in ms, or False if it failed.
    runs, burst = [None] * RUNS, [None] * BURST
    seq = []
    state = {"phase": "sequential"}

    def ready_line(n, wall):
        """Make the "all N sandboxes ready" line."""
        return Text.assemble((f"all {n} sandboxes ready in ", f"bold {LABEL}"),
                             (fmt_ms(wall), TIME))

    def boxes(results):
        """Show one box per sandbox. "▆▆" looks square in a terminal."""
        grid = Text()
        per_row = max(10, min(50, (main_width() - 6) // 3))
        for i, x in enumerate(results):
            grid.append("▆▆", style=BOX[state_of(x)])
            grid.append(" ")
            if (i + 1) % per_row == 0 and i + 1 < len(results):
                grid.append("\n")
        return grid

    def latency(ms):
        """Show a histogram of ms, or a wait marker."""
        head = Text(f"Latency of {len(ms)} sandboxes", style="bold white")
        if len(ms) < 2:
            return [Text(""), head, Text("…", style=MUTED)]
        hw = max(10, main_width() - 4 - 6)
        return [Text(""), head] + histogram(
            ms, hw, 4, HIST, [("p50", percentile(ms, 50)),
                              ("p95", percentile(ms, 95))], fill=HIST_FILL,
            ends_style=TIME, mark_style=f"bold {LABEL}", mark_time_style=TIME)

    def body():
        kata_ms = kata_startup_ms(kref)

        legend = Text.assemble(
            ("▆▆", BOX["waiting"]), (" Not Started   ", "white"),
            ("▆▆", BOX["starting"]), (" Started   ", "white"),
            ("▆▆", BOX["ready"]), (" Ready   ", "white"),
            ("▆▆", BOX["failed"]), (" Failed", "white"))

        seq_parts = [boxes(runs)]
        if "seq_wall" in state:
            seq_parts.append(Text("\n").append_text(
                ready_line(len(seq), state["seq_wall"])))
        if kata_ms and seq:
            med = statistics.median(seq)
            vmax = max(kata_ms, med)
            g = Table.grid(padding=(0, 1))
            g.add_column(width=12, justify="right")
            g.add_column(width=52)
            g.add_column()
            g.add_row(Text("gVisor", style=f"bold {GV}"), bar(med, vmax, 50, GV),
                      Text(f"{fmt_ms(med)} median", style="bold white"))
            g.add_row(Text("Kata (ref.)", style=f"bold {KATA}"),
                      bar(kata_ms, vmax, 50, KATA),
                      Text(fmt_ms(kata_ms), style="bold white"))
            seq_parts += [Text(""), g]
        elif not kata_ms:
            seq_parts.append(Text("Kata: not measured yet (see README TODO)",
                                  style=MUTED))
        if seq:
            seq_parts += latency(seq)
        n_done = sum(1 for x in runs if state_of(x) in ("ready", "failed"))
        started = any(state_of(x) != "waiting" for x in runs)
        parts = [legend,
                 Panel(Group(*seq_parts),
                       title=f"One at a time: {RUNS} sandboxes in sequence",
                       border_style="white",
                       subtitle=f"{n_done}/{RUNS} ready" if started
                       else None)]
        if kata_ms:
            parts.append(source_line(kref))

        done = [x for x in burst if state_of(x) == "ready"]
        burst_parts = [boxes(burst)]
        if "burst_wall" in state:
            burst_parts.append(Text("\n").append_text(
                ready_line(len(done), state["burst_wall"])))
        if state["phase"] == "burst":
            if done:
                burst_parts += latency(done)
            sub = f"{len(done)}/{len(burst)} ready"
        else:
            sub = None
        parts.append(Panel(Group(*burst_parts),
                           title=f"At once: {len(burst)} sandboxes concurrently",
                           border_style="white", subtitle=sub))
        return Group(*parts)

    def render():
        return with_activity(body())

    wait_to_start(render)
    with scene_live(render, refresh_per_second=20) as live:
        t0 = time.monotonic()
        for i in range(RUNS):
            runs[i] = STARTING
            dt = time_to_ready(rs, b, f"s{i:04d}")
            runs[i] = dt or False
            if dt:
                seq.append(dt)
            live.update(render())
        state["seq_wall"] = (time.monotonic() - t0) * 1000
        state["phase"] = "burst"

        # All workers start together at a barrier. Latency is still timed
        # from each sandbox's own `runsc run`. Workers do not redraw the
        # screen, because redraws from 200 threads made the launches slow.
        go = threading.Barrier(BURST + 1)

        def one(i):
            go.wait()
            burst[i] = time_to_ready(rs, b, f"b{i:04d}") or False

        with ThreadPoolExecutor(BURST) as ex:
            futs = [ex.submit(one, i) for i in range(BURST)]
            for i in range(BURST):
                burst[i] = STARTING
            t0 = time.monotonic()
            go.wait()
            for f in futs:
                f.result()
        state["burst_wall"] = (time.monotonic() - t0) * 1000
        live.update(render())

    FRAME.append(render())
    results["startup"] = {"seq_ms": seq, "burst_ms": burst,
                          "burst_wall_ms": state["burst_wall"]}
    # TODO: Measure Kata on a KVM host with this bundle. Put the result in
    # kata_reference.json as startup.value_ms.
