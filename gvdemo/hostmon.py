"""Host-side measurements: memory, CPU and processes of each sandbox."""

import os
import re
import threading
import time
from pathlib import Path

from .activity import activity


def meminfo_kib():
    out = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, v = line.split(":", 1)
            out[k] = int(v.split()[0])
    return out


_PCP_COUNT = re.compile(rb"^\s+count:\s+(\d+)", re.M)


def available_kib():
    """Return MemAvailable plus the per-CPU free pages.

    MemAvailable does not count per-CPU free pages. After many process
    exits, these pages can grow to 750 MiB and then shrink slowly. The sum
    stays stable.
    """
    with open("/proc/zoneinfo", "rb") as f:
        pcp = sum(int(c) for c in _PCP_COUNT.findall(f.read()))
    return meminfo_kib()["MemAvailable"] + pcp * os.sysconf("SC_PAGE_SIZE") // 1024


CGROUP_ROOT = Path("/sys/fs/cgroup")
# limit_node() sets this. None means no limit.
LIMIT = {"cgroup": None, "cpus": None, "mem_bytes": None}


def limit_node(name, cpus=None, mem_bytes=None):
    """Make a cgroup v2 group that has the limits of a smaller node.

    We use cpuset, not a CPU quota, so that runsc and Go see the CPU count.
    """
    cg = CGROUP_ROOT / name
    remove_cgroup(name)
    cg.mkdir(exist_ok=True)
    if cpus:
        (cg / "cpuset.cpus").write_text(f"0-{cpus - 1}")
        (cg / "cpuset.mems").write_text(
            (CGROUP_ROOT / "cpuset.mems.effective").read_text().strip())
    if mem_bytes:
        (cg / "memory.max").write_text(str(mem_bytes))
    (cg / "cgroup.subtree_control").write_text("+cpuset +cpu +memory +pids")
    LIMIT.update(cgroup=name, cpus=cpus, mem_bytes=mem_bytes)


def remove_cgroup(name, timeout_s=10.0):
    """Kill all processes in a cgroup tree, then remove the tree.

    cgroup.kill also stops sandboxes that runsc does not know about. Killed
    processes exit slowly, so we try again until timeout_s.
    """
    cg = CGROUP_ROOT / name
    try:
        (cg / "cgroup.kill").write_text("1")
    except OSError:
        pass  # no such cgroup, or a kernel without cgroup.kill (< 5.14)
    end = time.monotonic() + timeout_s
    while cg.exists():
        for d in sorted((p for p in cg.rglob("*") if p.is_dir()),
                        key=lambda p: len(p.parts), reverse=True) + [cg]:
            try:
                d.rmdir()
            except OSError:
                pass
        if not cg.exists() or time.monotonic() > end:
            return
        time.sleep(0.2)


def cpu_capacity():
    """Return the CPU count for the sandboxes."""
    return LIMIT["cpus"] or os.cpu_count()


def memory_use():
    """Return (bytes used, bytes allowed) for the limited group or the host."""
    if LIMIT["cgroup"] and LIMIT["mem_bytes"]:
        cur = (CGROUP_ROOT / LIMIT["cgroup"] / "memory.current").read_text()
        return int(cur), LIMIT["mem_bytes"]
    mi = meminfo_kib()
    return (mi["MemTotal"] - available_kib()) * 1024, mi["MemTotal"] * 1024


def cpu_busy_s():
    """Return the CPU seconds of the limited group or the host."""
    if LIMIT["cgroup"]:
        for line in (CGROUP_ROOT / LIMIT["cgroup"] / "cpu.stat").open():
            if line.startswith("usage_usec"):
                return int(line.split()[1]) / 1e6
    with open("/proc/stat") as f:
        v = [int(x) for x in f.readline().split()[1:]]
    return (sum(v) - v[3] - v[4]) / os.sysconf("SC_CLK_TCK")  # minus idle, iowait


def kernel_kib(mi):
    """Kernel memory that grows with process count."""
    return mi["PageTables"] + mi["Slab"] + mi["KernelStack"]


def wait_settled(tol_mib=6, window_s=2.0, timeout_s=20.0):
    """Wait until available memory is stable. Return (seconds, settled).

    Processes that just exited, such as the last scene's sandboxes, can take
    some time to free their memory. On an idle host, available_kib()
    changes by about 2 MiB in 2 s (4 MiB at p90).
    """
    t0 = time.monotonic()
    hist = []
    while True:
        now = time.monotonic()
        hist.append((now, available_kib()))
        while len(hist) > 1 and now - hist[1][0] >= window_s:
            hist.pop(0)
        vals = [h[1] for h in hist]
        if now - hist[0][0] >= window_s and \
                (max(vals) - min(vals)) / 1024 <= tol_mib:
            return now - t0, True
        if now - t0 >= timeout_s:
            return now - t0, False
        time.sleep(0.25)


def read_proc(path):
    """Read a small /proc file. This is faster than open()."""
    fd = os.open(path, os.O_RDONLY)
    try:
        return os.read(fd, 4096)
    finally:
        os.close(fd)


YOUNG_S = 2.0  # seconds to read a new process again on each scan


def sandbox_procs(root, cache):
    """Map each container ID to its host processes.

    The sentry and gofer command lines contain the root dir and end with
    the container ID. Their child processes are part of the same sandbox.
    cache maps pid to (ppid, cid or None, first seen).
    """
    marker = f"--root={root}".encode()
    now = time.monotonic()
    live = {int(d) for d in os.listdir("/proc") if d.isdigit()}
    for pid in list(cache):
        if pid not in live:
            del cache[pid]
    # A new process can show an old command line or get a new parent.
    stale = {pid for pid, e in cache.items() if now - e[2] < YOUNG_S}
    for pid in (live - cache.keys()) | stale:
        try:
            ppid = int(read_proc(f"/proc/{pid}/stat").rsplit(b")", 1)[1].split()[1])
            argv = read_proc(f"/proc/{pid}/cmdline").rstrip(b"\0").split(b"\0")
        except (OSError, IndexError, ValueError):
            continue
        born = cache[pid][2] if pid in cache else now
        cache[pid] = (ppid, argv[-1].decode() if marker in argv else None, born)
    children = {}
    for pid, (ppid, _, _) in cache.items():
        children.setdefault(ppid, []).append(pid)
    procs = {}
    for pid, (_, cid, _) in cache.items():
        if cid is None:
            continue
        stack = [pid]
        while stack:
            p = stack.pop()
            procs.setdefault(cid, []).append(p)
            stack.extend(c for c in children.get(p, []) if cache[c][1] is None)
    return procs


def _kib_field(rollup, name):
    i = rollup.index(b"\n" + name + b":")
    return int(rollup[i + len(name) + 2:rollup.index(b"kB", i)])


def proc_sample(pid):
    """Return (PSS KiB, Private_Dirty KiB, threads, CPU ns), or None.

    We use schedstat because utime and stime have 10 ms steps.
    """
    try:
        d = read_proc(f"/proc/{pid}/smaps_rollup")
        pss = _kib_field(d, b"Pss")
        dirty = _kib_field(d, b"Private_Dirty")
        tids = os.listdir(f"/proc/{pid}/task")
    except (OSError, ValueError):
        return None
    cpu = 0
    for t in tids:
        try:
            cpu += int(read_proc(f"/proc/{pid}/task/{t}/schedstat").split(None, 1)[0])
        except (OSError, IndexError, ValueError):
            pass
    return pss, dirty, len(tids), cpu


class Sampler(threading.Thread):
    """Sample all sandboxes under root at an interval in a background thread.

    interval_s holds the real interval, which is longer if a scan is slow.
    """

    def __init__(self, root, interval, history=600, include=None):
        super().__init__(daemon=True)
        self.root, self.interval, self.history = root, interval, history
        self.include = include or (lambda cid: True)
        self.base = meminfo_kib()
        self.base_avail = available_kib()
        self.t0 = time.monotonic()
        self.series = []     # dicts: t, n, host_mib, pss_mib, dirty_mib, ...
        self.per_box = {}    # cid -> {"pss_kib", "dirty_kib", "cpu_cores", ...}
        self.interval_s = self.scan_s = 0.0
        self.lock = threading.Lock()
        self.stop_ev = threading.Event()
        self._prev_cpu, self._prev_t = {}, None
        self._prev_busy = cpu_busy_s()
        self._pids = {}

    def run(self):
        while not self.stop_ev.is_set():
            t = time.monotonic()
            self.sample()
            self.stop_ev.wait(max(0.0, self.interval - (time.monotonic() - t)))

    def stop(self):
        self.stop_ev.set()
        if self.is_alive():
            self.join()
        activity.set_status("sampler", None)

    def sample(self):
        start = time.monotonic()
        boxes = {}
        cpu_now = {}
        for cid, pids in sandbox_procs(self.root, self._pids).items():
            if not self.include(cid):
                continue
            pss = dirty = threads = cpu = n = 0
            for p in pids:
                s = proc_sample(p)
                if s:
                    pss += s[0]
                    dirty += s[1]
                    threads += s[2]
                    cpu += s[3]
                    n += 1
            # cpu_ms includes the boot work that the rate does not show.
            boxes[cid] = {"pss_kib": pss, "dirty_kib": dirty,
                          "threads": threads, "procs": n, "cpu_ms": cpu / 1e6}
            cpu_now[cid] = cpu
        t = time.monotonic()
        dt = t - self._prev_t if self._prev_t else None
        total_cores = 0.0
        for cid, b in boxes.items():
            prev = self._prev_cpu.get(cid)
            b["cpu_cores"] = (cpu_now[cid] - prev) / 1e9 / dt \
                if dt and prev is not None else None
            total_cores += b["cpu_cores"] or 0
        mi = meminfo_kib()
        busy = cpu_busy_s()
        host_cores = (busy - self._prev_busy) / dt if dt else 0.0
        self._prev_busy = busy
        point = {
            "t": t - self.t0, "n": len(boxes),
            "host_mib": (self.base_avail - available_kib()) / 1024,
            "pss_mib": sum(b["pss_kib"] for b in boxes.values()) / 1024,
            "dirty_mib": sum(b["dirty_kib"] for b in boxes.values()) / 1024,
            "kernel_mib": (kernel_kib(mi) - kernel_kib(self.base)) / 1024,
            "cpu_cores": total_cores if dt else None,
            # This includes the runsc commands that start sandboxes.
            "host_cores": host_cores,
            "procs": sum(b["procs"] for b in boxes.values()),
            "threads": sum(b["threads"] for b in boxes.values()),
        }
        with self.lock:
            self.series.append(point)
            del self.series[:-self.history]
            self.per_box = boxes
            self.interval_s = dt or 0.0
            self.scan_s = t - start
        self._prev_cpu, self._prev_t = cpu_now, t
        activity.set_status(
            "sampler", f"sampler: {point['n']} sandboxes · {point['procs']} "
                       f"host processes · {point['threads']} threads · "
                       f"scan {self.scan_s * 1000:.0f} ms")

    def snapshot(self):
        with self.lock:
            return list(self.series), dict(self.per_box), self.interval_s, \
                self.scan_s


def drop_caches():
    """Sync, then drop the host page cache."""
    os.sync()
    Path("/proc/sys/vm/drop_caches").write_text("3\n")


def host_facts():
    facts = {}
    try:
        facts["machine"] = Path("/sys/class/dmi/id/product_name").read_text().strip()
    except OSError:
        facts["machine"] = "unknown"
    facts["kvm"] = os.path.exists("/dev/kvm")
    with open("/proc/cpuinfo") as f:
        flags = next((l for l in f if l.startswith("flags")), "")
    facts["virt_flags"] = " vmx " in flags or " svm " in flags
    facts["cpus"] = os.cpu_count()
    facts["limit_cpus"] = LIMIT["cpus"]
    facts["limit_mem_gib"] = LIMIT["mem_bytes"] / 2**30 \
        if LIMIT["mem_bytes"] else None
    facts["mem_gib"] = round(os.sysconf("SC_PAGE_SIZE") *
                             os.sysconf("SC_PHYS_PAGES") / 2**30)
    facts["kernel"] = os.uname().release
    return facts
