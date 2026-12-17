# gVisor live demo: startup, checkpoint/restore, density

[![CI](https://github.com/milantracy/gvisor-demo/actions/workflows/ci.yml/badge.svg)](https://github.com/milantracy/gvisor-demo/actions/workflows/ci.yml)

A terminal demo for talks. It starts real gVisor sandboxes on your machine
and shows the results live. Kata Containers figures are published values
from `kata_reference.json`. The demo shows the source of each value,
except the cloud note in the `anywhere` scene.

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
    uv sync          # makes .venv with the dependencies from uv.lock
    sudo ./demo.py   # runs in .venv
    ```

If `.venv` does not match `uv.lock`, `demo.py` runs `uv sync` again before
it starts. Under `sudo`, uv runs as the owner of the clone, so `.venv`
stays yours. If root owns the clone, or the owner has no home directory,
uv runs as root: install uv for root. After `uv sync`, the demo does not
need network access to start.

Use a terminal of at least 110×45.

The `systemd` scene needs Docker. On the first run, it also needs network
access to build its image (about 620 MB). Its Chromium step plays a YouTube
video. To skip this scene, name the other scenes:
`sudo ./demo.py intro anywhere startup churn cr density summary`.

To run the tests: `uv run python -m unittest discover tests`.

## Run

```
sudo ./demo.py              # all scenes
sudo ./demo.py startup cr   # some scenes
sudo ./demo.py --kiosk      # loop without a presenter, 7 s per scene
sudo ./demo.py --no-limit   # let sandboxes use the full host
```

Keys:

| When | Enter | `s` | `r` | `b` | `q` |
|---|---|---|---|---|---|
| Before a scene | start | skip | | back | quit |
| After a scene | next | | run again | back | quit |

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

With `--cpus 8`, sandbox churn peaks at 80/s (172/s on all 32 CPUs).

## Scenes

| Scene | What it shows | Say |
|---|---|---|
| `intro` | The gVisor logo. | "All numbers are measured live on this machine." |
| `anywhere` | Checks for `/dev/kvm` and vmx/svm. A sandbox boots and prints its kernel version and `dmesg`. | "A microVM can't start on this cloud VM. gVisor can." |
| `systemd` | systemd boots as PID 1 in a sandbox (see the [blog post](https://gvisor.dev/blog/2026/09/17/systemd-in-gvisor/)). Then press Enter: systemd starts [Carbonyl](https://github.com/fathyb/carbonyl), a terminal Chromium, which plays YouTube. Press `q` to stop it. This sandbox uses the host network (`--network=host`). | "A real init system, booted in under a second. It runs a browser as a service." |
| `startup` | 200 sandboxes one after another, then 200 at once, with latency histograms. Latency is from `runsc run` until the app prints its first line. | "About 75 ms until a sandbox is ready. 200 at once in about 1.3 s." |
| `churn` | Workers create and destroy sandboxes for 5 s at 1, 10, 20, 50 and 100 at once. | "Created, ready and gone in about 80 ms. About 145 per second on 16 CPUs." |
| `cr` | A Python app warms up (128 MiB index). The demo checkpoints it, restores it, then restores 10 copies at once. | "Pay warm-up once. Each copy starts warm in about 110 ms. Kata has no checkpoint command." |
| `density` | Starts up to 5,000 idle sandboxes in batches and measures each one. It stops about 512 MiB below the memory limit, or at `--density-mem PCT`. | "About 15 MiB per sandbox, against about 138 MB for a Kata VM. Idle sandboxes use no CPU." |
| `summary` | A table of all results, with sample sizes and sources. | |

## Results on this host

GCE, 32 vCPU, runsc release-20260727, systrap.

| Result | Value |
|---|---|
| Startup latency | 78 ms median, p95 88 ms (n=200). 200 at once: all ready in about 1.7 s. |
| Checkpoint, 128 MiB app | 54 ms (to page cache) |
| Restore | 109 ms from page cache, 410 ms from disk (`--cr-cold`) |
| 10 restores at once | 169 ms median, all serving in 208 ms |
| Private memory per idle sandbox | 15.2 MiB median (n=300) |
| Host RAM per idle sandbox | 17.8 MiB (PSS 15.6 + kernel 2.3) |
| Sandbox churn, peak | About 145/s with 20 at once (16-CPU limit) |
| Idle CPU per sandbox | 0 millicores (0 context switches in 10 s) |

## Caveats

- **Kata was not measured.** This host has no nested virtualization. The
  startup scene shows no Kata value until one is measured.
- **Memory uses the Kata source's metric**: private dirty pages. The
  density projection compares gVisor host RAM (with kernel memory) to Kata
  private memory. This favours Kata. The projection counts only memory,
  not CPU, PIDs or disk. The Kata source writes "MB", and the demo shows
  its value as published.
- **Restore reads from the page cache by default.** `--cr-cold` drops the
  page cache first. This slows the host for a short time.
- **We chose the warm-up in `cr`.** The speed-up depends on `--cr-mb`.
  The app runs the host's `/usr/bin/python3`, from the host's `/usr`
  mounted read-only.
- **The workload is small**: busybox with `--network=none`. Real images and
  networks add time for both runtimes.
- **These are demo runs, not benchmarks.** For a publication, use n≥32 and
  confidence intervals.
- Kata checkpoint status is from its
  [Limitations.md](https://github.com/kata-containers/kata-containers/blob/main/docs/Limitations.md).
  Upstream work is in progress
  ([#13653](https://github.com/kata-containers/kata-containers/issues/13653)).

## TODO

- Measure Kata startup (QEMU and Cloud Hypervisor) on a KVM host with the
  same busybox bundle. Put the result in `kata_reference.json` as
  `startup.value_ms` with its `source`. Measure Kata memory again the same
  way.

## How density is measured

A sampler measures each sandbox every `--sample-interval` seconds
(default 0.5). It stops `--idle-window` seconds (default 5) after the last
start.

| Metric | Source |
|---|---|
| Private memory | `Private_Dirty` in `smaps_rollup` |
| PSS | `Pss` in `smaps_rollup` |
| Host RAM | Drop in `MemAvailable` plus per-CPU free pages (`/proc/zoneinfo`), divided by sandboxes. `MemAvailable` alone drifts by up to 500 MiB after a burst of starts. |
| Kernel memory | Change in `PageTables + Slab + KernelStack` |
| CPU | `/proc/<pid>/task/*/schedstat` |
| Startup latency, busy host | `--probes` single starts after each batch |

The demo measures startup on a busy host with probes, not with the ramp.
Parallel starts wait on a kernel lock: `pivot_root` holds `namespace_sem`
and walks all host threads. Probe results: 78–86 ms with 200 sandboxes
running, 104 ms with 1000.

Run `./demo.py --help` for all options.
