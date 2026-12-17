# gVisor live demo: startup, checkpoint/restore, density

[![CI](https://github.com/milantracy/gvisor-demo/actions/workflows/ci.yml/badge.svg)](https://github.com/milantracy/gvisor-demo/actions/workflows/ci.yml)

A terminal demo for gVisor sandboxes. It starts real sandboxes on your
Linux host and shows the results live: startup latency, sandbox churn,
checkpoint and restore, density, and systemd with Chromium in a sandbox.
Kata Containers figures are published values from `kata_reference.json`,
each with its source (except the cloud note in the `anywhere` scene). The
demo runs as root, with Python from a uv `.venv`.

## Get started

You need a Linux host with root access. These steps are for Ubuntu or
Debian.

1.  Install `busybox`, `zstd`, and [uv](https://docs.astral.sh/uv/):

    ```
    sudo apt install busybox-static zstd
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="$HOME/.local/bin:$PATH"   # uv is in ~/.local/bin
    ```

2.  Install `runsc` (see the
    [gVisor install guide](https://gvisor.dev/docs/user_guide/install/)):

    ```
    ARCH=$(uname -m)
    URL=https://storage.googleapis.com/gvisor/releases/release/latest/${ARCH}
    wget ${URL}/gvisor.tar.zstd ${URL}/gvisor.tar.zstd.sha512
    sha512sum -c gvisor.tar.zstd.sha512
    sudo tar --zstd -xf gvisor.tar.zstd -C /usr/local/bin
    rm -f gvisor.tar.zstd gvisor.tar.zstd.sha512
    ```

3.  Get the demo, make its Python environment, and run it:

    ```
    git clone https://github.com/milantracy/gvisor-demo.git
    cd gvisor-demo
    uv sync                          # makes .venv from uv.lock
    sudo .venv/bin/python demo.py    # root runs the Python in .venv
    ```

Run `uv sync` as yourself, not with `sudo`, so that `.venv` stays yours.
Run it again after a `git pull` that changes `uv.lock`. After `uv sync`,
the demo does not need network access to start.

Use a terminal of at least 110×45.

The `systemd` scene needs Docker. On the first run, it also needs network
access to build its image (about 620 MB). Its Chromium step plays a YouTube
video. To skip this scene, name the other scenes:
`sudo .venv/bin/python demo.py intro anywhere startup churn cr density summary`.

To run the tests: `uv run python -m unittest discover tests`.

## Run

```
sudo .venv/bin/python demo.py              # all scenes
sudo .venv/bin/python demo.py startup cr   # some scenes
sudo .venv/bin/python demo.py --kiosk      # loop without a presenter, 7 s per scene
sudo .venv/bin/python demo.py --no-limit   # let sandboxes use the full host
```

Notes:

- The **Behind the scenes** panel shows each runsc command. It is at the
  side on terminals of 170 columns or more, else at the bottom
  (`--activity side|bottom|off`).
- Titles use double-size text. In iTerm2, use `--title-size normal`.
- Ctrl-C or a closed terminal stops the demo and removes all sandboxes.
- Raw results go to `/tmp/gvisor-demo/gvisor-demo-results.json`.

## Resource limit

By default, all sandboxes share one cgroup v2 group with 16 CPUs and
32 GiB. Use `--cpus N` and `--memory SIZE` to change the limit. Use
`--no-limit` to remove the limit. Use it also if the host has no
cgroup v2. A yellow line under each scene title shows the limit.

The limit applies to all sandbox processes and their memory, including
kernel memory and page cache. It does not apply to the demo's Python
process or to the first moments of each `runsc` command. The demo reduces
a limit that is larger than the host.

## Scenes

| Scene | What it is for |
|---|---|
| `intro` | Opens the talk with the gVisor logo. All numbers after it are measured live on this host. |
| `anywhere` | Shows that gVisor runs where a microVM cannot, such as a cloud VM without nested virtualization. The demo checks for `/dev/kvm` and vmx/svm, then boots a sandbox that prints its kernel version and `dmesg`. |
| `systemd` | Shows that a real init system runs in a sandbox. systemd boots as PID 1 (see the [blog post](https://gvisor.dev/blog/2026/09/17/systemd-in-gvisor/)). Press Enter: systemd starts [Carbonyl](https://github.com/fathyb/carbonyl), a terminal Chromium, as a service and plays YouTube. Press `q` to stop it. This sandbox uses the host network (`--network=host`). |
| `startup` | Shows how fast a sandbox is ready. 200 sandboxes start one after another, then 200 at once, with latency histograms. Latency is from `runsc run` until the app prints its first line. |
| `churn` | Shows how many sandboxes a host can create and destroy per second. Workers run for 5 s at 1, 10, 20, 50 and 100 sandboxes at once. |
| `cr` | Shows that checkpoint and restore skip the warm-up. A Python app builds a 128 MiB index. The demo checkpoints it, restores it, then restores 10 copies at once. Kata has no checkpoint command (see its [Limitations.md](https://github.com/kata-containers/kata-containers/blob/main/docs/Limitations.md)). |
| `density` | Shows how many idle sandboxes fit on one host and what each one costs, against a Kata VM. Up to 5,000 sandboxes start in batches. The ramp stops about 512 MiB below the memory limit, or at `--density-mem PCT`. |
| `summary` | Ends with a table of all results, with sample sizes and sources. |

## How density is measured

A sampler measures each sandbox every 0.5 s. It stops 5 s after the last
start.

| Metric | Source |
|---|---|
| Private memory | `Private_Dirty` in `smaps_rollup` |
| PSS | `Pss` in `smaps_rollup` |
| Host RAM | Drop in `MemAvailable` plus per-CPU free pages (`/proc/zoneinfo`), divided by sandboxes. `MemAvailable` alone drifts by up to 500 MiB after a burst of starts. |
| Kernel memory | Change in `PageTables + Slab + KernelStack` |
| CPU | `/proc/<pid>/task/*/schedstat` |
| Startup latency, busy host | One single start after each batch |

The demo measures startup on a busy host with probes, not with the ramp.
Parallel starts wait on a kernel lock: `pivot_root` holds `namespace_sem`
and walks all host threads.

Run `uv run demo.py --help` for all options.
