"""Linux GB10 safety checks and counters for one bounded VM capacity trial."""

import fcntl
import math
import os
import select
import shutil
import stat
import subprocess
import time
import xml.etree.ElementTree as xml
from contextlib import ExitStack, contextmanager
from pathlib import Path
from threading import Lock

from tools.launcher import vm_demo

MIB = 1 << 20
CGROUP = Path("/sys/fs/cgroup")
HOST_RESERVE = 32 * 1024
SESSION_RESERVE = 8 * 1024
UNIT_STOP_MIB = 5 * 1024
EXIT_GRACE = 0.5  # seconds for the last threads of a pinned task to finish


class Refused(RuntimeError):
    """Fixed messages only. Never echo process command lines or worker output."""


@contextmanager
def exclusive(path, wait=0):
    # The operator owns this pre-existing coordination file. Never create,
    # truncate, replace or unlink it, even on a failed launch.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Refused("expected a regular coordination file")
        if wait:
            # flock(1) queues with other hardware users on the same file
            # description. The parent retains the lock when the helper exits.
            result = subprocess.run(
                ["flock", "--exclusive", "--timeout", str(wait), str(fd)],
                pass_fds=(fd,),
                timeout=wait + 2,
                capture_output=True,
            )
            if result.returncode:
                raise Refused("hardware in use")
        else:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise Refused("hardware in use") from exc
        if not os.path.samestat(os.fstat(fd), path.lstat()):
            raise Refused("coordination file changed")
        try:
            vm_demo.check_idle()
        except RuntimeError as exc:
            raise Refused("another game or reservation is active") from exc
        yield
    finally:
        os.close(fd)


def parse_gpu(raw):
    """Keep only aggregate telemetry. PIDs are for detecting foreign work in memory."""
    root = xml.fromstring(raw)
    gpu = root.find("gpu")
    if gpu is None or "GB10" not in gpu.findtext("product_name", ""):
        raise Refused("expected GB10 device zero")

    def number(field):
        text = gpu.findtext(field) or "N/A"
        if text.startswith("N/A"):
            return None
        value = float(text.split()[0])
        if not math.isfinite(value):
            raise Refused("invalid GPU counters")
        return value

    metrics = {
        "driver": root.findtext("driver_version"),
        "gpu_pct": number("utilization/gpu_util"),
        "memory_busy_pct": number("utilization/memory_util"),
        "encoder_pct": number("utilization/encoder_util"),
        "decoder_pct": number("utilization/decoder_util"),
        "sessions": number("encoder_stats/session_count"),
        "gpu_c": number("temperature/gpu_temp"),
        "sm_mhz": number("clocks/sm_clock"),
        "watts": number("gpu_power_readings/instant_power_draw"),
        "throttled": any(
            item.text == "Active"
            for item in gpu.findall("clocks_event_reasons/*")
            if "thermal" in item.tag or "hw_slowdown" in item.tag
        ),
    }
    if any(metrics[k] is None for k in ("gpu_pct", "gpu_c", "encoder_pct", "decoder_pct")):
        raise Refused("missing GPU load or thermal counters")
    processes = {int(item.text) for item in gpu.findall("processes/process_info/pid")}
    return metrics, processes


def gpu_sample():
    return parse_gpu(
        subprocess.run(
            ["nvidia-smi", "-i", "0", "-q", "-x"],
            capture_output=True,
            check=True,
            timeout=3,
        ).stdout
    )


def fields(path):
    return {key.strip(":"): int(value) for key, value, *_ in map(str.split, path.read_text().splitlines())}


def pressure(kind):
    row = Path("/proc/pressure", kind).read_text().splitlines()[0]
    return float(row.split()[1].split("=")[1])


def cpu():
    # user and nice include guest. Do not count guest time twice.
    row = list(map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
    return sum(row) - row[3] - row[4], sum(row)


def host_sample():
    gpu, processes = gpu_sample()
    memory = fields(Path("/proc/meminfo"))
    return {
        **gpu,
        "available_mib": memory["MemAvailable"] // 1024,
        "shm_free_mib": shutil.disk_usage("/dev/shm").free // MIB,
        "disk_free_mib": shutil.disk_usage("/tmp").free // MIB,
        "load1": round(os.getloadavg()[0], 2),
        "cpu_psi": pressure("cpu"),
        "memory_psi": pressure("memory"),
        "io_psi": pressure("io"),
        "zone_c": max(int(p.read_text()) for p in Path("/sys/class/thermal").glob("thermal_zone*/temp"))
        / 1000,
    }, processes


def check(host, *, admit=False, idle=False):
    # Stop well before memory.high or thermal throttling. A soft limit on
    # each disposable unit is a second line of defence, never a test target.
    extra = SESSION_RESERVE if admit or idle else 0
    if host["memory_psi"] > 0.1:
        raise Refused("memory pressure")
    if host["available_mib"] < HOST_RESERVE + extra:
        raise Refused("memory headroom")
    if host["shm_free_mib"] < 12 * 1024 + extra or host["disk_free_mib"] < HOST_RESERVE:
        raise Refused("scratch headroom")
    if (
        host.get("throttled")
        or host["gpu_c"] >= (65 if idle else 75)
        or host["zone_c"] >= (75 if idle else 85)
    ):
        raise Refused("thermal headroom")
    if host["io_psi"] > 5:
        raise Refused("I/O pressure")
    if host["cpu_psi"] > (5 if idle else 25) or host["cpu_pct"] >= (30 if idle else 90):
        raise Refused("CPU pressure")
    if admit and (host["cpu_pct"] >= 75 or host["cpu_psi"] >= 15):
        raise Refused("CPU headroom")
    if idle and host["load1"] > len(os.sched_getaffinity(0)) / 2:
        raise Refused("host load")
    if idle and (host["sessions"] or max(host["encoder_pct"], host["decoder_pct"]) > 0):
        raise Refused("video engine busy")
    if idle and host["gpu_pct"] > 10:
        raise Refused("GPU busy")
    if admit and max(host["gpu_pct"], host["encoder_pct"], host["decoder_pct"]) >= 80:
        raise Refused("GPU or video engine headroom")


def members(group):
    result = set(map(int, (group / "cgroup.procs").read_text().split()))
    for path in group.glob("*/**/cgroup.procs"):
        try:
            result.update(map(int, path.read_text().split()))
        except FileNotFoundError:
            pass
    return result


def group_usage(group):
    """Cgroup charges include tmpfs and kernel memory. Separate from mapped PSS."""
    events = fields(group / "memory.events")
    if any(events[name] for name in ("high", "max", "oom", "oom_kill")):
        raise Refused("unit memory pressure")
    charged = int((group / "memory.current").read_text()) / MIB
    # The kernel keeps a high-water mark even for a short-lived boot copy
    # that disappears before the next sample. Compare before rounding.
    peak = int((group / "memory.peak").read_text()) / MIB
    if max(charged, peak) > UNIT_STOP_MIB:
        refusal = Refused("unit memory headroom")
        refusal.sample = {"charged_mib": charged, "peak_mib": peak}
        raise refusal
    stat = fields(group / "memory.stat")
    cpu = fields(group / "cpu.stat")
    return {
        "charged_mib": round(charged, 1),
        "peak_mib": round(peak, 1),
        "tmpfs_mib": round(stat["shmem"] / MIB, 1),
        "anon_mib": round(stat["anon"] / MIB, 1),
        # file already includes shmem. Do not bill tmpfs a second time.
        "other_file_mib": round((stat["file"] - stat["shmem"]) / MIB, 1),
        "cpu_s": cpu["usage_usec"] / 1e6,
        "throttle_ms": cpu.get("throttled_usec", 0) / 1000,
        "time": time.monotonic(),
    }


def stalls(group):
    """Cgroup PSI totals include tasks that exited before the next snapshot."""
    values = {}
    for kind in ("cpu", "io"):
        try:
            lines = (group / f"{kind}.pressure").read_text().splitlines()
        except (FileNotFoundError, PermissionError):
            continue
        for line in lines:
            if line.startswith("some "):
                fields = dict(part.split("=", 1) for part in line.split()[1:])
                values[kind + "_stall_ms"] = int(fields["total"]) / 1000
    return values


def counters(pid, group):
    path = Path("/proc", str(pid))
    try:
        return fields(path / "io"), fields_rollup(path / "smaps_rollup")
    except PermissionError:
        # Workers launched under the KVM group can have different credentials.
        # Only an explicit operator opt-in reads these two numeric files, and
        # only while the task belongs to this disposable service.
        if not group or "-test-" not in group.name or pid not in members(group):
            raise
        output = subprocess.run(
            ["/usr/bin/sudo", "-n", "--", "/usr/bin/cat", path / "io", path / "smaps_rollup"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=3,
            text=True,
        )
        if output.returncode or pid not in members(group):
            raise
        values = {}
        for line in output.stdout.splitlines():
            key, value, *_ = line.split()
            if key.endswith(":") and value.isdecimal():
                values[key[:-1]] = int(value)
        return values, values


def mapped(pids, *, group=None):
    """PSS apportions shared mappings across processes. RSS sums would duplicate pages."""
    pss = private = reads = writes = skipped = 0
    for pid in pids:
        try:
            usage, data = counters(pid, group)
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            skipped += 1
            continue
        reads += usage["read_bytes"]
        writes += usage["write_bytes"]
        pss += data["Pss"]
        private += data["Private_Clean"] + data["Private_Dirty"]
    return {
        "pss_mib": round(pss / 1024, 1),
        "private_mib": round(private / 1024, 1),
        "shared_pss_mib": round((pss - private) / 1024, 1),
        "reads_mib": round(reads / MIB, 2),
        "writes_mib": round(writes / MIB, 2),
        "unreadable": skipped,
    }


def fields_rollup(path):
    with path.open() as file:
        next(file)  # mapping range
        return {key.rstrip(":"): int(value) for key, value, *_ in map(str.split, file)}


def unreaped_member(pid, fd, groups):
    """Until it is reaped, a pinned task still names its exact cgroup in procfs."""
    try:
        membership = Path(f"/proc/{pid}/cgroup").read_text()
        if not any(
            group.is_relative_to(CGROUP)
            and membership == f"0::{Path('/') / group.relative_to(CGROUP)}\n"
            and group.is_dir()
            for group in groups
        ):
            return False
        # Check *after* reading membership. A reaped task's pidfd reports
        # -1 even if an unrelated process has already reused its number.
        info = Path(f"/proc/self/fdinfo/{fd}").read_text()
        return any(line.split() == ["Pid:", str(pid)] for line in info.splitlines())
    except (OSError, UnicodeError):
        return False


@contextmanager
def watch_exits(previous, groups):
    """Pin previously observed trial tasks across the GPU and cgroup reads."""
    poller = select.poll()
    pinned = {}
    with ExitStack() as stack:
        owned = set()
        if previous:
            for pid in previous:
                try:
                    fd = os.pidfd_open(pid)
                except ProcessLookupError:
                    continue
                stack.callback(os.close, fd)
                pinned[fd] = pid
                poller.register(fd, select.POLLIN)
            # Establish ownership again *after* opening the descriptors.
            for group in groups:
                try:
                    owned.update(members(group))
                except FileNotFoundError:
                    # No evidence of ownership. The regular read below still
                    # requires every expected group and its pressure counters.
                    continue

        def ended():
            result = set()
            for fd, event in poller.poll(0):
                if event & select.POLLIN:
                    pid = pinned[fd]
                    if pid in owned or unreaped_member(pid, fd, groups):
                        result.add(pid)
            return result

        def exited(expected=frozenset()):
            """Owned exits so far. Wait briefly for expected tasks that were pinned.

            An exiting task leaves cgroup.procs before its last thread closes
            the GPU and its descriptor reports the exit. Only tasks pinned
            before the driver reading qualify. A new task never waits.
            """
            expected = set(expected)
            waiting = {pid: fd for fd, pid in pinned.items() if pid in expected}
            deadline = time.monotonic() + EXIT_GRACE
            while True:
                # Record membership while procfs still has it. The parent
                # may reap the task as soon as it exits.
                for pid, fd in waiting.items():
                    if pid not in owned and unreaped_member(pid, fd, groups):
                        owned.add(pid)
                result = ended()
                if (
                    expected <= result
                    or expected != waiting.keys()
                    or not expected <= owned
                    or time.monotonic() >= deadline
                ):
                    return result
                time.sleep(0.005)

        yield exited


class Monitor:
    def __init__(self, scope, units, *, worker_pss=False):
        self.worker_pss = worker_pss
        self.scope = scope
        self.units = units
        self.groups = []
        self.retiring = set()
        self.baseline = None
        self.owned_contexts = set()
        self.samples = []
        self.instances = {}
        self.encoders = {}
        self.previous = cpu()
        self.lock = Lock()

    def sample(self, *, idle=False, admit=False):
        with self.lock:
            return self._sample(idle=idle, admit=admit)

    def _sample(self, *, idle, admit):
        if vm_demo.personal_game_active():
            raise Refused("a personal game started")
        if vm_demo.other_disposable_active(self.units):
            raise Refused("a different disposable VM started")
        with watch_exits(self.owned_contexts, [self.scope, *self.groups]) as exited:
            return self._read(idle, admit, exited)

    def _read(self, idle, admit, exited):
        host, processes = host_sample()
        busy, total = cpu()
        old_busy, old_total = self.previous
        self.previous = busy, total
        host["cpu_pct"] = round(100 * (busy - old_busy) / max(1, total - old_total), 2)
        try:
            check(host, idle=idle, admit=admit)
        except Refused as exc:
            # Preserve only aggregate telemetry, never the foreign PID list.
            exc.sample = {"idle": idle, "admit": admit, **host}
            raise
        groups = [self.scope, *self.groups]
        group_pids, usage = [], []
        for group in groups:
            try:
                pids = members(group)
                usage.append(group_usage(group))
            except FileNotFoundError:
                if group not in self.retiring or group.exists():
                    raise
            else:
                # A removed group cannot establish live GPU ownership.
                group_pids.append(pids)
        if idle and self.baseline is None:
            self.baseline = processes
        unknown = processes.difference(self.baseline, *group_pids)
        if unknown:
            # An exiting encoder can disappear from cgroup.procs before
            # the driver retires its context. Require a proven exit and
            # a second clean driver reading. A live or unowned process
            # always stops the trial, even if it disappears on a later read.
            if not unknown <= exited(unknown):
                raise Refused("new foreign GPU context")
            fresh, current = gpu_sample()
            check(host | fresh, idle=idle, admit=admit)
            # Trial processes can start during the wait, such as the spare
            # encoders of games that just paused. Read membership after the
            # driver, so every new context still needs a current trial cgroup.
            for group in groups:
                try:
                    group_pids.append(members(group))
                except FileNotFoundError:
                    if group not in self.retiring or group.exists():
                        raise
            if current.difference(self.baseline & processes, *group_pids):
                raise Refused("new foreign GPU context")
            processes &= current
            host["verified_exits"] = len(unknown)
        self.baseline.intersection_update(processes)
        self.owned_contexts = processes - self.baseline
        host["baseline_context_pids"] = len(self.baseline)
        host["trial_context_pids"] = len(self.owned_contexts)
        self.samples.append({**host, "groups": usage})
        return host


def process_cpu(pids):
    ticks = 0
    for pid in pids:
        try:
            stat = Path("/proc", str(pid), "stat").read_text().rsplit(")", 1)[1].split()
        except (FileNotFoundError, ProcessLookupError):
            continue
        ticks += int(stat[11]) + int(stat[12])
    return ticks / os.sysconf("SC_CLK_TCK")


def processes(group, name):
    result = set()
    for pid in members(group):
        try:
            if Path("/proc", str(pid), "comm").read_text().strip() == name:
                result.add(pid)
        except (FileNotFoundError, ProcessLookupError):
            continue
    return result


def video_process(group, profile):
    # Only examine ffmpeg in an owned test unit. Do not save its arguments.
    pids = processes(group, "ffmpeg")
    if len(pids) != 1:
        raise Refused("expected one active encoder per VM")
    args = Path("/proc", str(next(iter(pids))), "cmdline").read_bytes().split(b"\0")
    mode = {
        b"-c:v": b"av1_nvenc",
        b"-b:v": f"{profile.mbps}M".encode(),
        b"-framerate": str(profile.fps).encode(),
        b"-video_size": f"{profile.height * 16 // 9}x{profile.height}".encode(),
        b"-preset": b"p5" if profile.fps <= 60 else b"p4",
    }
    for flag, expected in mode.items():
        if flag not in args or args[args.index(flag) + 1] != expected:
            raise Refused("encoder setting changed")
    return pids


def snapshot(monitor, profile, phase):
    """Separate the viewer tree from the Python library relay and VM services."""
    seats = []
    for group in monitor.groups:
        vmm = processes(group, "virtax-vmm")
        if len(vmm) != 1 or monitor.instances.setdefault(group, vmm) != vmm:
            raise Refused("missing or replaced VMM")
        encoders = video_process(group, profile) if phase == "playing" else processes(group, "ffmpeg")
        if phase == "playing" and monitor.encoders.setdefault(group, encoders) != encoders:
            raise Refused("encoder restarted during play")
        seats.append(
            {
                **group_usage(group),
                **stalls(group),
                **mapped(members(group), group=group if monitor.worker_pss else None),
                "encoder_processes": len(encoders),
                "encoder_cpu_s": process_cpu(encoders),
                "vmm_cpu_s": process_cpu(vmm),
            }
        )
    # Restrict viewer accounting to Playwright and the Chromium process tree.
    # A simultaneous nvidia-smi sample is charged to the scope, not the viewer.
    viewer = set()
    for pid in members(monitor.scope):
        try:
            name = Path("/proc", str(pid), "comm").read_text().strip()
            if name.startswith(("chrome", "headless_shell", "chromium", "node", "MainThread")):
                viewer.add(pid)
        except (FileNotFoundError, ProcessLookupError):
            pass
    if phase == "playing" and len(viewer) < 2:
        raise Refused("missing browser processes")
    return {
        "phase": phase,
        "scope": {**group_usage(monitor.scope), **stalls(monitor.scope)},
        "seats": seats,
        "viewer": {
            **mapped(viewer),
            "cpu_s": process_cpu(viewer),
            "processes": len(viewer),
            "time": time.monotonic(),
        },
        "relay": {**mapped({os.getpid()}), "cpu_s": time.process_time(), "time": time.monotonic()},
    }


def device_summary(samples):
    if not samples:
        raise Refused("missing host samples")
    result = {}
    for field in (
        "gpu_pct",
        "memory_busy_pct",
        "encoder_pct",
        "decoder_pct",
        "sessions",
        "gpu_c",
        "zone_c",
        "cpu_pct",
        "cpu_psi",
        "memory_psi",
        "io_psi",
        "watts",
        "sm_mhz",
        "available_mib",
        "shm_free_mib",
        "baseline_context_pids",
        "trial_context_pids",
    ):
        values = [s[field] for s in samples if s[field] is not None]
        if values:
            result[field] = {
                "mean": round(sum(values) / len(values), 2),
                "min": min(values),
                "max": max(values),
            }
    result["samples"] = len(samples)
    result["verified_exits"] = sum(s.get("verified_exits", 0) for s in samples)
    return result


def interval(before, after, samples):
    result = device_summary(samples)
    delta = after["seats"][0]["time"] - before["seats"][0]["time"]

    def cost(one, two):
        keys = (
            "cpu_s",
            "encoder_cpu_s",
            "vmm_cpu_s",
            "throttle_ms",
            "reads_mib",
            "writes_mib",
            "cpu_stall_ms",
            "io_stall_ms",
        )
        row = {name: round(two[name] - one[name], 3) for name in keys if name in one and name in two}
        # A short-lived task may have disappeared between snapshots.
        for name, value in row.items():
            if value < 0:
                row[name] = None
        # A task missing from just the first snapshot can produce a
        # positive difference that includes all its earlier I/O.
        if one.get("unreadable") or two.get("unreadable"):
            for name in ("reads_mib", "writes_mib"):
                if name in row:
                    row[name] = None
        elapsed = two["time"] - one["time"] if "time" in one else delta
        if elapsed <= 0:
            raise Refused("invalid process sampling interval")
        row["seconds"] = round(elapsed, 3)
        row["cores"] = round(row["cpu_s"] / elapsed, 3) if row["cpu_s"] is not None else None
        for kind in ("cpu", "io"):
            if (wait := row.get(kind + "_stall_ms")) is not None:
                row[kind + "_stall_pct"] = round(wait / (elapsed * 10), 3)
        return row

    result["seconds"] = round(delta, 3)
    result["scope"] = cost(before["scope"], after["scope"])
    result["viewer"] = cost(before["viewer"], after["viewer"])
    result["relay"] = cost(before["relay"], after["relay"])
    result["seats"] = [cost(a, b) for a, b in zip(before["seats"], after["seats"], strict=True)]
    return result
