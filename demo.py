"""gVisor live demo: startup latency, checkpoint/restore, and density.

The demo measures all gVisor numbers live on this host with runsc.
Kata Containers numbers are published figures from kata_reference.json.

Usage: sudo .venv/bin/python demo.py [all|intro|anywhere|systemd|startup|churn|cr|density|summary] [options]
"""

import argparse
import fcntl
import json
import os
import shutil
import signal
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORKDIR = Path("/tmp/gvisor-demo/work")  # bundles, logs, images, runsc state
REFERENCE = HERE / "kata_reference.json"


# Root must leave no .pyc files in the clone: the owner could not update or
# remove them.
if os.geteuid() == 0:
    sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))  # also works with -I or PYTHONSAFEPATH

try:
    import rich  # noqa: F401
except ImportError:
    sys.exit("rich is missing: run `uv sync`, then "
             "`sudo .venv/bin/python demo.py`.")

from gvdemo.hostmon import limit_node, remove_cgroup  # noqa: E402
from gvdemo.rootdir import root_only_dir  # noqa: E402
from gvdemo.runsc import Runsc  # noqa: E402
from gvdemo.scenes import SCENES  # noqa: E402
from gvdemo.activity import activity  # noqa: E402
from gvdemo.ui import (ACTIVITY, FRAME, HEADER, KIOSK_DELAY_S,  # noqa: E402
                       START, TITLE, SceneNav, ask_next, console,
                       watch_resize)


def parse_size(text):
    """Convert '16G', '512M' or a byte count to bytes."""
    if not text:
        return None
    units = {"K": 2**10, "M": 2**20, "G": 2**30, "T": 2**40}
    t = text.strip().upper().rstrip("IB")
    if t and t[-1] in units:
        return int(float(t[:-1]) * units[t[-1]])
    return int(t)


def take_lock(workdir):
    """Lock workdir for this run and return the open lock file.

    Each run deletes all sandboxes in workdir, so allow only one run.
    """
    root_only_dir(workdir.parent)
    lock = open(workdir.parent / f".{workdir.name}.lock", "a+")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.seek(0)
        pid = lock.read().strip() or "?"
        lock.close()
        sys.exit(f"Another demo (pid {pid}) is running. Stop it first.")
    lock.seek(0)
    lock.truncate()
    lock.write(str(os.getpid()))
    lock.flush()
    return lock


def parse_args(argv=None):
    # No prefixes: an unknown or old option must fail. It must not match a
    # longer option (--runs would match --runsc).
    ap = argparse.ArgumentParser(description=__doc__, allow_abbrev=False,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    # No choices=: Python 3.10 and 3.11 check an empty list against them and
    # fail. No scenes means all.
    names = ["all", *SCENES]
    ap.add_argument("scenes", nargs="*", metavar="SCENE",
                    help="one of: " + ", ".join(names))
    ap.add_argument("--runsc", default=shutil.which("runsc") or "runsc")
    ap.add_argument("--platform", default=None, help="runsc --platform")
    ap.add_argument("--cr-cold", action="store_true",
                    help="restore from disk: drop the host page cache first")
    ap.add_argument("--restores", type=int,
                    default=10, help="checkpoint/restore: copies restored "
                                     "at once from one image")
    ap.add_argument("--density", type=int, default=5000,
                    help="density: sandboxes to start")
    ap.add_argument("--density-mem", type=float, default=None, metavar="PCT",
                    help="density: stop once memory use reaches PCT%% of "
                         "the memory limit (or of host RAM with --no-limit), "
                         "and say so on screen; without it the ramp fills "
                         "the memory, stopping just short of the limit")
    ap.add_argument("--cpus", type=int, default=16, metavar="N",
                    help="limit all sandboxes to N CPUs, like a smaller node "
                         "(default 16)")
    ap.add_argument("--memory", default="32G", metavar="SIZE",
                    help="limit all sandboxes to SIZE of memory (default 32G)")
    ap.add_argument("--no-limit", action="store_true",
                    help="no cgroup limit: sandboxes may use the whole host")
    ap.add_argument("--title-size", choices=["large", "normal"],
                    default="large",
                    help="large: double-size scene titles (macOS Terminal.app, "
                         "xterm, Windows Terminal, Konsole); use normal in "
                         "terminals without them, such as iTerm2")
    ap.add_argument("--activity", choices=["auto", "side", "bottom", "off"],
                    default="auto",
                    help="behind-the-scenes panel: beside the scene when the "
                         "terminal is 170+ columns (auto), side, bottom, off")
    ap.add_argument("--kiosk", action="store_true",
                    help="run the scenes in a loop, unattended, moving on "
                         f"after {KIOSK_DELAY_S} s on each finished scene; "
                         "Ctrl-C stops")
    args = ap.parse_args(argv)
    bad = [s for s in args.scenes if s not in names]
    if bad:
        ap.error(f"unknown scene: {', '.join(bad)} (choose from "
                 f"{', '.join(names)})")
    return args


def main():
    args = parse_args()

    if os.geteuid() != 0:
        sys.exit("runsc needs root: run `sudo .venv/bin/python demo.py`.")
    # Clean up on SIGHUP and SIGTERM as on Ctrl-C. --kiosk needs this.
    def stop(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)
    watch_resize()
    START["wait"] = not args.kiosk
    ACTIVITY["mode"] = args.activity
    TITLE["large"] = args.title_size == "large"
    scenes = args.scenes
    if not scenes or "all" in scenes:
        scenes = list(SCENES)
    ref = json.loads(REFERENCE.read_text()) if REFERENCE.exists() else {}
    lock = take_lock(WORKDIR)  # noqa: F841 (held until exit)
    cg_name = None
    if not args.no_limit:
        # Reduce a limit that is larger than the host.
        cpus = min(args.cpus, os.cpu_count()) if args.cpus else None
        total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
        mem = parse_size(args.memory)
        mem = min(mem, total) if mem else None
        if cpus != args.cpus or (mem and mem < parse_size(args.memory)):
            console.print(f"[yellow]This host has {os.cpu_count()} CPUs and "
                          f"{total / 2**30:.0f} GiB; limiting to what it has.")
        cg_name = "gvisor-demo"
        limit_node(cg_name, cpus, mem)
    flags = [f"--platform={args.platform}"] if args.platform else []
    rs = Runsc(args.runsc, WORKDIR, flags)
    rs.cleanup()
    rs.root.mkdir(parents=True, exist_ok=True)
    results = {}
    loop = 1
    try:
        i = 0
        while i < len(scenes):
            s = scenes[i]
            FRAME.clear()
            HEADER.clear()
            activity.clear()
            nav = None
            try:
                SCENES[s](rs, ref, args, results)
            except SceneNav as e:
                nav = e.choice
            except Exception as e:
                if not args.kiosk:
                    raise
                # In kiosk mode, show the failure and continue.
                console.print(f"\n[bold red]Scene {s} failed:[/] {e}")
                with console.status("Cleaning up after the failure…"):
                    rs.cleanup()
                    rs.root.mkdir(parents=True, exist_ok=True)
            last = i == len(scenes) - 1
            upcoming = scenes[0] if args.kiosk and last else \
                None if last else scenes[i + 1]
            if nav is None:
                choice = ask_next(args, last=last, upcoming=upcoming,
                                  note=f"Kiosk · loop {loop} · " if args.kiosk
                                  else "", first=i == 0)
            else:
                # The first scene has no previous scene.
                choice = "again" if nav == "back" and i == 0 else nav
            if choice == "quit":
                break
            if choice in ("again", "back"):
                if choice == "back":
                    i -= 1
                with console.status("Cleaning up for a fresh run…"):
                    rs.cleanup()
                    rs.root.mkdir(parents=True, exist_ok=True)
                continue
            i += 1
            if args.kiosk and i == len(scenes):
                with console.status("Cleaning up for the next loop…"):
                    rs.cleanup()
                    rs.root.mkdir(parents=True, exist_ok=True)
                results = {}
                loop += 1
                i = 0
    except KeyboardInterrupt:
        pass
    finally:
        with console.status("Cleaning up sandboxes…"):
            rs.cleanup()
            if cg_name:
                remove_cgroup(cg_name)


if __name__ == "__main__":
    main()
