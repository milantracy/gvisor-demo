#!/usr/bin/env python3
"""gVisor live demo: startup latency, checkpoint/restore, and density.

Every gVisor number on screen is measured live on this host with runsc.
Kata Containers numbers are published reference figures, loaded from
kata_reference.json, and are always shown with their source.

Usage: sudo ./demo.py [all|intro|anywhere|systemd|startup|churn|cr|density|summary] [options]
"""

import argparse
import fcntl
import hashlib
import io
import json
import os
import pwd
import shutil
import signal
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
VENV = HERE / ".venv"
BOOTSTRAP = "GVDEMO_BOOTSTRAP"  # set before the demo starts again in .venv


def venv_owner():
    """Return the pwd entry of the user who must own .venv, or None.

    If root runs the demo in a clone that a user owns, it is that user.
    None means: run uv as the current user. If the owner has no pwd entry
    or no home, root runs uv and owns .venv.
    """
    uid = os.stat(HERE).st_uid
    if os.geteuid() != 0 or uid == 0:
        return None
    try:
        user = pwd.getpwuid(uid)
    except KeyError:
        return None
    # uv needs a home for its cache.
    return user if Path(user.pw_dir).is_dir() else None


def root_home():
    return Path(pwd.getpwuid(0).pw_dir).resolve()


INSTALL_UV = "https://docs.astral.sh/uv/getting-started/installation/"


def find_uv(user):
    """Find uv in the home of the user who runs it, or on PATH.

    The PATH from sudo does not include ~/.local/bin. Root uses its home
    from the password database, not $HOME, which sudo can keep.
    """
    if user:
        home = Path(user.pw_dir)
    elif os.geteuid() == 0:
        home = root_home()
    else:
        home = Path.home()
    for d in (".local/bin", ".cargo/bin"):
        if os.access(home / d / "uv", os.X_OK):
            return str(home / d / "uv")
    found = shutil.which("uv")
    who = (f"user {user.pw_name}, who owns {HERE}" if user else
           "root" if os.geteuid() == 0 else "this user")
    # Another user cannot run a uv in root's home.
    if found and user and root_home() != Path("/") and \
            Path(found).resolve().is_relative_to(root_home()):
        sys.exit(f"uv is only in root's home ({found}). Install uv as {who}: "
                 f"see {INSTALL_UV}")
    if found:
        return found
    sys.exit(f"This demo needs uv. Install it as {who}: see {INSTALL_UV}")


def clean_env(home, name):
    """Return a small environment for uv, as `sudo -u user -H` gives."""
    env = {k: v for k, v in os.environ.items()
           if k in ("PATH", "LANG", "TERM") or k.lower().endswith("_proxy")}
    env.update(HOME=home, USER=name, LOGNAME=name)
    return env


def uv_run_args(user):
    """Return the subprocess.run arguments for uv.

    Under root, uv gets a clean environment, so variables that sudo keeps
    cannot change what uv does. As the owner, uv also gets their ids.
    """
    if user:
        return dict(user=user.pw_uid, group=user.pw_gid,
                    extra_groups=os.getgrouplist(user.pw_name, user.pw_gid),
                    env=clean_env(user.pw_dir, user.pw_name))
    if os.geteuid() == 0:
        return dict(env=clean_env(str(root_home()), "root"))
    # The demo runs .venv/bin/python, so uv must sync .venv.
    return dict(env={k: v for k, v in os.environ.items()
                     if k != "UV_PROJECT_ENVIRONMENT"})


def ensure_venv():
    """Run this script again in .venv. Under root, uv runs as venv_owner()."""
    if Path(sys.prefix).resolve() == VENV.resolve():
        os.environ.pop(BOOTSTRAP, None)
        return
    if os.environ.get(BOOTSTRAP):
        sys.exit(f"{VENV}/bin/python does not run in {VENV}. "
                 f"Remove {VENV} and start again.")
    user = venv_owner()
    run = uv_run_args(user)
    sync = [find_uv(user), "sync", "--quiet", "--locked",
            "--project", str(HERE)]
    # Sync only if .venv is out of date: --compile-bytecode takes about
    # 140 ms. The .pyc files make imports faster.
    if subprocess.run([*sync, "--check"], stderr=subprocess.DEVNULL,
                      **run).returncode:
        if subprocess.run([*sync, "--compile-bytecode"], **run).returncode:
            hint = "" if os.access(HERE, os.W_OK) else " Run it with sudo."
            sys.exit(f"uv sync failed: could not set up {VENV}.{hint}")
    python = VENV / "bin" / "python"
    if not os.access(python, os.X_OK):
        sys.exit(f"uv sync did not make {python}.")
    # As root: -B writes no .pyc files into the clone or .venv, because the
    # owner cannot update or remove root-owned files with uv later. -I
    # ignores PYTHON* variables and the user site directory.
    flags = ["-I", "-B"] if os.geteuid() == 0 else []
    os.environ[BOOTSTRAP] = "1"
    os.execv(python, [str(python), *flags, str(Path(__file__).resolve()),
                      *sys.argv[1:]])


# rich is only in .venv, so this must run before the imports below.
if __name__ == "__main__":
    ensure_venv()

sys.path.insert(0, str(HERE))  # also works under `python3 -I`

from rich.console import Console  # noqa: E402

from gvdemo.hostmon import limit_node, remove_cgroup  # noqa: E402
from gvdemo.runsc import Runsc  # noqa: E402
from gvdemo.scenes import SCENES  # noqa: E402
from gvdemo.activity import activity  # noqa: E402
from gvdemo.ui import (ACTIVITY, FRAME, HEADER, START, TITLE,  # noqa: E402
                       SceneNav, ask_next, console, watch_resize)


def parse_size(text):
    """'16G', '512M' or a byte count, to bytes; None stays None."""
    if not text:
        return None
    units = {"K": 2**10, "M": 2**20, "G": 2**30, "T": 2**40}
    t = text.strip().upper().rstrip("IB")
    if t and t[-1] in units:
        return int(float(t[:-1]) * units[t[-1]])
    return int(t)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    # No default list: Python 3.12 checks a list default against choices as
    # one value and rejects it. No scenes given means all of them.
    ap.add_argument("scenes", nargs="*", choices=["all", *SCENES])
    ap.add_argument("--runsc", default=shutil.which("runsc") or "runsc")
    ap.add_argument("--platform", default=None, help="runsc --platform")
    ap.add_argument("--workdir", default="/tmp/gvisor-demo/work")
    ap.add_argument("--reference", default=str(HERE / "kata_reference.json"))
    ap.add_argument("--runs", type=int, default=200, help="sequential startups")
    ap.add_argument("--burst", type=int, default=200, help="concurrent startups")
    ap.add_argument("--churn-levels", default="1,10,20,50,100",
                    help="sandbox churn: sandboxes starting at once, per level")
    ap.add_argument("--churn-seconds", type=float, default=5,
                    help="sandbox churn: seconds to run each level")
    ap.add_argument("--cr-mb", type=int, default=128,
                    help="checkpoint/restore: size of the app's in-memory "
                         "index, MiB (sets its warm-up time)")
    ap.add_argument("--cr-cold", action="store_true",
                    help="restore from disk: drop the host page cache first")
    ap.add_argument("--restores", "--clones", dest="clones", type=int,
                    default=10, help="checkpoint/restore: copies restored "
                                     "at once from one image")
    ap.add_argument("--density", type=int, default=5000,
                    help="density: sandboxes to start")
    ap.add_argument("--density-mem", type=float, default=None, metavar="PCT",
                    help="density: stop once memory use reaches PCT%% of "
                         "the memory limit (or of host RAM with --no-limit), "
                         "and say so on screen; without it the ramp fills "
                         "the memory, stopping just short of the limit")
    # Measured at 1,500 sandboxes: batches of 100 with 1 probe ramp in 34 s,
    # batches of 20 with 3 probes in 46 s; 32 workers instead of 20 changed
    # little, as starts queue on a host-wide kernel lock (pivot_root).
    ap.add_argument("--step", type=int, default=100,
                    help="density: sandboxes per batch")
    ap.add_argument("--parallel", type=int, default=32,
                    help="density: sandboxes starting at the same time")
    ap.add_argument("--probes", type=int, default=1,
                    help="density: one-at-a-time start probes after each "
                         "batch")
    ap.add_argument("--sample-interval", type=float, default=0.5,
                    help="seconds between density samples")
    ap.add_argument("--idle-window", type=float, default=5,
                    help="seconds to watch the sandboxes idle after the ramp")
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
    ap.add_argument("--activity-width", type=int, metavar="N",
                    help="width of the side panel (default: what is left "
                         "beyond 130 columns, 56 to 90)")
    ap.add_argument("--svg", metavar="DIR",
                    help="save each scene's final screen as DIR/<scene>.svg")
    ap.add_argument("--auto", type=float, default=0,
                    help="advance scenes after N seconds instead of Enter")
    ap.add_argument("--kiosk", action="store_true",
                    help="run the scenes in a loop, unattended, moving on "
                         "after --kiosk-delay seconds; Ctrl-C stops")
    ap.add_argument("--kiosk-delay", type=float, default=7, metavar="S",
                    help="kiosk: seconds to show each finished scene "
                         "(default 7)")
    args = ap.parse_args()

    if os.geteuid() != 0:
        sys.exit("runsc needs root: run with sudo")
    # A closed terminal (SIGHUP) or a kill (SIGTERM) must still clean up
    # sandboxes and the cgroup, like Ctrl-C does; this matters for --kiosk.
    def stop(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)
    watch_resize()  # redraw cleanly when the terminal is resized or zoomed
    if args.kiosk:
        args.auto = args.kiosk_delay
    START["wait"] = not args.auto
    ACTIVITY["mode"] = args.activity
    TITLE["large"] = args.title_size == "large"
    ACTIVITY["width"] = args.activity_width
    scenes = args.scenes
    if not scenes or "all" in scenes:
        scenes = list(SCENES)
    ref = json.loads(Path(args.reference).read_text()) \
        if Path(args.reference).exists() else {}
    # Every run starts by deleting all sandboxes under its work dir, so two
    # runs on one work dir would destroy each other's sandboxes. Refuse.
    lock_path = Path(args.workdir).parent / f".{Path(args.workdir).name}.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock = open(lock_path, "a+")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.seek(0)
        sys.exit(f"another demo run (pid {lock.read().strip() or '?'}) is "
                 f"using {args.workdir}; stop it, or pass a different "
                 "--workdir")
    lock.seek(0)
    lock.truncate()
    lock.write(str(os.getpid()))
    lock.flush()
    cg_name = None
    if not args.no_limit:
        # A limit larger than the host means the host: say so, don't fail.
        cpus = min(args.cpus, os.cpu_count()) if args.cpus else None
        total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
        mem = parse_size(args.memory)
        mem = min(mem, total) if mem else None
        if cpus != args.cpus or (mem and mem < parse_size(args.memory)):
            console.print(f"[yellow]This host has {os.cpu_count()} CPUs and "
                          f"{total / 2**30:.0f} GiB; limiting to what it has.")
        # One group per work dir; the run lock makes it ours alone.
        cg_name = "gvisor-demo-" + hashlib.sha1(
            str(Path(args.workdir).resolve()).encode()).hexdigest()[:8]
        limit_node(cg_name, cpus, mem)
    flags = [f"--platform={args.platform}"] if args.platform else []
    rs = Runsc(args.runsc, args.workdir, flags)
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
            nav = None  # set when a scene is left at its start prompt
            try:
                SCENES[s](rs, ref, args, results)
            except SceneNav as e:
                nav = e.choice
            except Exception as e:
                if not args.kiosk:
                    raise
                # Unattended: show the failure, clean up, and keep going.
                console.print(f"\n[bold red]Scene {s} failed:[/] {e}")
                with console.status("Cleaning up after the failure…"):
                    rs.cleanup()
                    rs.root.mkdir(parents=True, exist_ok=True)
            if args.svg and nav is None:
                rec = Console(record=True, width=console.width,
                              file=io.StringIO(), force_terminal=True)
                for r in FRAME:
                    rec.print(r)
                os.makedirs(args.svg, exist_ok=True)
                rec.save_svg(os.path.join(args.svg, f"{s}.svg"),
                             title=f"gVisor demo · {s}")
            last = i == len(scenes) - 1
            upcoming = scenes[0] if args.kiosk and last else \
                None if last else scenes[i + 1]
            if nav is None:
                choice = ask_next(args, last=last, upcoming=upcoming,
                                  note=f"Kiosk · loop {loop} · " if args.kiosk
                                  else "", first=i == 0)
            else:
                # The first scene has no previous one: show it again.
                choice = "again" if nav == "back" and i == 0 else nav
            if choice == "quit":
                break
            if choice in ("again", "back"):
                if choice == "back":
                    i -= 1
                # Clean state: no sandboxes, images, logs or bundles left
                # from the previous attempt.
                with console.status("Cleaning up for a fresh run…"):
                    rs.cleanup()
                    rs.root.mkdir(parents=True, exist_ok=True)
                continue
            i += 1
            if args.kiosk and i == len(scenes):
                # Start the next loop from a clean state.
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
