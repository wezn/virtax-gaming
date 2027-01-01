"""Score synthetic players by default. --hardware runs one bounded, exclusive GB10 trial."""

import argparse
import asyncio
import hashlib
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import time
from contextlib import AsyncExitStack
from dataclasses import asdict
from pathlib import Path

from tools.launcher import capacity_host as host
from tools.launcher import capacity_step, identity, vm_demo
from tools.launcher.capacity import (
    MAX_PLAYERS,
    PROFILES,
    WINDOW_MS,
    cohort,
    curve,
    schedule,
    score,
    simulate,
)


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=PROFILES, help="Fixed game workload (default range60)")
    parser.add_argument("--players", type=int, choices=range(1, MAX_PLAYERS + 1), default=1)
    parser.add_argument("--hardware", action="store_true", help="Use real VMs on an idle host")
    parser.add_argument(
        "--invited", action="store_true", help="Use separate local test accounts over HTTPS"
    )
    parser.add_argument("--lock", type=Path, help="Existing hardware coordination file")
    parser.add_argument(
        "--pause-expiry", action="store_true", help="Sample one paused VM after the spare encoder expires"
    )
    parser.add_argument(
        "--compute-only",
        action="store_true",
        help="Run only the bounded CUDA load, without a game or browser",
    )
    parser.add_argument(
        "--worker-pss", action="store_true", help="Use sudo -n cat for restricted test worker counters"
    )
    parser.add_argument("--wait", type=int, default=0, help="Queue for the lock for at most 900 seconds")
    parser.add_argument("--curve", type=Path, nargs="+", help="Read reports from one matched series")
    parser.add_argument(
        "--previous", type=Path, nargs="+", help="Screen one more player using saved trials"
    )
    parser.add_argument("--out", type=Path, help="Create a new JSON report")
    args = parser.parse_args(argv)
    if args.invited and (not args.hardware or args.compute_only):
        parser.error("Only game hardware trials use test accounts")
    if args.previous and (args.players < 2 or args.compute_only or args.curve):
        parser.error("Use previous game trials for one step above the first player")
    if args.hardware and args.players > capacity_step.MANUAL_MAX and not args.previous:
        parser.error("Above four players provide all preceding reports with --previous")
    if args.compute_only and (
        not args.hardware or args.profile or args.players != 1 or args.worker_pss or args.pause_expiry
    ):
        parser.error("Run the compute-only hardware diagnostic separately from game settings")
    if args.pause_expiry and (not args.hardware or args.players != 1):
        parser.error("The extended pause check requires one hardware player")
    args.profile = args.profile or "range60"
    if args.curve and (args.hardware or args.players != 1):
        parser.error("Read a curve separately from running a trial")
    if args.hardware and (not args.lock or not args.out):
        parser.error("Hardware trials require --lock and --out")
    if not 0 <= args.wait <= 900:
        parser.error("Invalid lock timeout")
    if not args.hardware and (args.lock or args.wait or args.worker_pss):
        parser.error("A dry run never acquires a hardware lock")
    return args


def dry_run(profile, count):
    players = [score(profile, i, simulate(profile, i)) for i in range(count)]
    return {"source": "simulation", "capacity": None, **cohort(profile, players)}


def assets(start, helper):
    """Fingerprint a validated local cache and worker helper without logging their contents."""
    from tools.stage import CHECKOUT

    basis = hashlib.sha256()
    for path in (start, CHECKOUT / "worker/gpu/tests" / helper):
        basis.update(hashlib.sha256(path.read_bytes()).digest())
    return basis.hexdigest()


def prepared(profile):
    """Capacity trials should never turn into an unbounded first-run build."""
    from tools.launcher import flight_cache, vm_check

    if profile.game == "slipstream":
        if flight_cache.current() is None:
            raise host.Refused("prepare a clean Slipstream checkpoint first")
        return assets(flight_cache.ROOT / "ready.json", "mesa_vm.py")
    template = vm_check.windows()
    if not template.private_boot or not template.valid():
        raise host.Refused("prepare a copy-on-write Range template first")
    return assets(template.path / "version.json", "venus_vm.py")


def checkpoint_vmm():
    """Identify the actual optional helper, even across local rebuilds at the same pin."""
    from tools.launcher import flight_cache

    if flight_cache.private_boot_available():
        with flight_cache.VMM.open("rb") as binary:
            return hashlib.file_digest(binary, "sha256").hexdigest()
    return None


def preparation(profile, session):
    # Also catch a failed restore followed by a successful fresh boot.
    expected = (
        "Clean graphics checkpoint"
        if profile.game == "slipstream"
        else "Copy-on-write disk · 2 shader hits"
    )
    if session["machine"]["start"] != expected:
        raise host.Refused("the prepared game fell back to a different startup path")
    return session["preparationMs"]


async def viewer(browser, target, vm, profile):
    if isinstance(target, str):
        url = target
        page = await browser.new_page(viewport={"width": 1456, "height": 864})
    else:
        # Reload the authenticated library with the same probe and settings.
        page = target
        url = page.url
    page.set_default_timeout(10000)
    errors = []
    page.on("pageerror", lambda _: errors.append(True))
    await page.add_init_script(path=Path(__file__).with_suffix(".js"))
    await page.add_init_script(f"""
        localStorage.setItem("virtax-fps", "{profile.fps}")
        localStorage.setItem("virtax-quality", "{profile.quality}")
    """)
    await page.goto(url)
    await page.evaluate("game => capacityGame(game)", vm.game)
    await page.locator("#vmTab").click()
    card = page.locator(f'.game[data-id="{vm.game}"]')
    await card.locator("small", has_text="Ready until").wait_for()
    await card.locator(".card").click()
    await page.locator("#stats", has_text="AV1").wait_for()
    await page.wait_for_function("capacityLamp() === false")
    return page, errors


async def challenge(pages):
    """Only the addressed game may react. Release every control before the timed run."""
    for owner, page in enumerate(pages):
        for down in (True, False):
            await page.evaluate("down => capacityKey(down)", down)
            await page.wait_for_function("down => capacityLamp() === down", arg=down, timeout=1500)
            await asyncio.sleep(0.1)
            lamps = await asyncio.gather(*(p.evaluate("capacityLamp()") for p in pages))
            if lamps != [i == owner and down for i in range(len(pages))]:
                raise host.Refused("input crossed sessions")


async def play(profile, rooms, browser, monitor):
    playing = []
    setup = []
    for target, vm in rooms:
        await asyncio.to_thread(monitor.sample, admit=True)
        started = time.monotonic()
        playing.append(await viewer(browser, target, vm, profile))
        session = vm.state()["session"]
        setup.append(
            {
                "preparation_ms": preparation(profile, session),
                "private_boot": session["machine"].get("privateBoot", profile.game == "range"),
                "connect_and_first_ms": round(1000 * (time.monotonic() - started), 2),
            }
        )
    pages = [page for page, _ in playing]
    await challenge(pages)
    cdp = await browser.new_browser_cdp_session()
    processes = (await cdp.send("SystemInfo.getProcessInfo"))["processInfo"]
    if not processes or not {p["id"] for p in processes} <= host.members(monitor.scope):
        raise host.Refused("viewer escaped its resource limits")
    await cdp.detach()
    sessions = [vm.state()["session"]["sid"] for _, vm in rooms]
    if len(set(sessions)) != len(rooms):
        raise host.Refused("duplicate session")
    before = await asyncio.to_thread(host.snapshot, monitor, profile, "playing")
    first = len(monitor.samples)
    epoch = time.time() * 1000 + 1500
    data = await asyncio.gather(
        *(
            page.evaluate(
                "args => measureCapacity(args)",
                {
                    "epoch": epoch,
                    "duration": WINDOW_MS,
                    "schedule": schedule(i),
                },
            )
            for i, page in enumerate(pages)
        )
    )
    samples = monitor.samples[first:]
    after = await asyncio.to_thread(host.snapshot, monitor, profile, "playing")
    results = []
    for i, ((_, vm), (_, errors), trace) in enumerate(zip(rooms, playing, data, strict=True)):
        state = vm.state()
        if state["phase"] != "playing" or state["session"]["sid"] != sessions[i]:
            raise host.Refused("VM changed during measurement")
        trace["errors"] += len(errors)
        result = score(profile, i, trace)
        for field in ("motion", "buttons", "audioPackets", "errors"):
            result[field] = trace[field]
        results.append(result)
    # Simulate abrupt viewer loss. No End, release or pause command.
    for page in reversed(pages):
        await page.close()
    await asyncio.gather(*(vm_demo.wait_for(vm, "paused", 10) for _, vm in rooms))
    paused = await resting(monitor, profile, "paused")
    return {
        **cohort(profile, results),
        "setup": setup,
        "playing": after,
        "cost": host.interval(before, after, samples),
        "paused": paused,
    }


async def resting(monitor, profile, phase):
    before = await asyncio.to_thread(host.snapshot, monitor, profile, phase)
    first = len(monitor.samples)
    await asyncio.sleep(2)
    samples = monitor.samples[first:]
    after = await asyncio.to_thread(host.snapshot, monitor, profile, phase)
    return {**after, "cost": host.interval(before, after, samples)}


async def launch_browser(stack):
    from playwright.async_api import async_playwright

    playwright = await stack.enter_async_context(async_playwright())
    # Chromium normally asks the user's systemd manager to move it out
    # of our scope. Keep its descendants charged to the test, including
    # software decoding, and give the browser no desktop session bus.
    browser = await playwright.chromium.launch(
        env={
            "PATH": os.environ["PATH"],
            "LANG": "C.UTF-8",
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/dev/null",
        }
    )
    stack.push_async_callback(browser.close)
    return browser


async def measure(stack, monitor, profile, rooms, *, invited=0):
    from tools.launcher.vm_idle_test import encoder_group

    if invited:
        from tools.launcher.vm_capacity_accounts import invited_rooms

        browser = await launch_browser(stack)
        rooms.extend(await invited_rooms(stack, browser, profile.game, invited, monitor))
    for _, vm in rooms:
        await asyncio.to_thread(monitor.sample, admit=True)
        await vm.enable(**profile.settings(), capacity=True, keep=False)
        group = (await encoder_group(vm)).parent
        if group in monitor.groups or group.name != vm.unit + ".service":
            raise host.Refused("expected separate test units")
        monitor.groups.append(group)
        await vm_demo.wait_for(vm, "ready", 90)
        await asyncio.sleep(0.6)
    preloaded = await resting(monitor, profile, "preloaded")
    if not invited:
        browser = await launch_browser(stack)
    result = await play(profile, rooms, browser, monitor)
    return {"source": "hardware", "chromium": browser.version, "preloaded": preloaded, **result}


async def guarded(task, monitor):
    try:
        async with asyncio.timeout(140):
            while not task.done():
                done, _ = await asyncio.wait([task], timeout=0.5)
                if not done:
                    await asyncio.to_thread(monitor.sample)
            return await task
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def cleanup_one(vm):
    # The normal path retires via the service API. Also cover cancellation
    # between systemd-run and the first state file. Only random test units
    # from this process are eligible for fallback cleanup.
    if (
        vm.owner_pid != os.getpid()
        or vm.game not in ("range", "slipstream")
        or vm.directory != vm_demo.RUNTIME / vm.unit
    ):
        raise host.Refused("unexpected cleanup target")
    if vm.player is not None:
        if vm.unit != identity.trial_unit(vm.player, vm.game):
            raise host.Refused("unexpected cleanup target")
    elif not re.fullmatch(rf"virtax-{vm.game}-test-[0-9a-f]{{10}}", vm.unit):
        raise host.Refused("unexpected cleanup target")
    unit = vm.unit + ".service"
    command = ["systemctl", "--user"]
    for action in ("show", "stop", "show"):
        args = [action, unit]
        if action == "show":
            args += ["--property=ActiveState", "--value"]
        child = await asyncio.create_subprocess_exec(
            *command,
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        async with asyncio.timeout(45):
            out, _ = await child.communicate()
        if action == "show" and out.strip() in (b"inactive", b"failed"):
            break
    else:
        raise host.Refused("test unit still active")
    if vm.directory.exists():
        raise host.Refused("test runtime directory remains")


async def cleanup(units):
    results = await asyncio.gather(*(cleanup_one(vm) for vm in units), return_exceptions=True)
    for result in results:
        if isinstance(result, BaseException):
            raise result


def comparison(chromium, driver):
    """Fingerprint the actual launcher and test protocol, including uncommitted edits."""
    from tools.stage import PIN, ROOT

    basis = hashlib.sha256()
    files = [ROOT / "tools" / name for name in ("gamecast.py", "venus.py", "slipstream.py")]
    for folder in ("tools/launcher", "examples/launcher", "examples/slipstream"):
        files.extend((ROOT / folder).glob("*"))
    for path in sorted(files):
        if path.suffix in {".js", ".py", ".html", ".c", ".frag"}:
            basis.update(str(path.relative_to(ROOT)).encode())
            basis.update(path.read_bytes())
    return {
        "launcher": basis.hexdigest(),
        "chromium": chromium,
        "driver": driver,
        "worker_pin": PIN,
        "cpu_count": len(os.sched_getaffinity(0)),
    }


async def compute(monitor):
    from tools.launcher import vm_contention_test
    from tools.stage import ROOT

    binary = ROOT / ".build/measurements/gpu_load"
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise host.Refused("build tools/windows/gpu_load.cu first")
    before = host.group_usage(monitor.scope)
    async with asyncio.timeout(25):
        async with vm_contention_test.compete(binary, 2500, 4) as job:
            first = len(monitor.samples)
            await asyncio.sleep(6)
            devices = host.device_summary(monitor.samples[first:])
    after = host.group_usage(monitor.scope)
    return {
        "source": "compute-only",
        "players": [],
        "capacity": None,
        "job": job,
        "cost": devices,
        "scope_cpu_s": round(after["cpu_s"] - before["cpu_s"], 3),
        "peak_mib": after["peak_mib"],
    }


async def trial(args, scope, *, expected=None, projection=None):
    monitor = host.Monitor(scope, set(), worker_pss=args.worker_pss)
    for _ in range(3):
        await asyncio.sleep(0.5)
        await asyncio.to_thread(monitor.sample, idle=True)
    idle = monitor.samples[-1]
    if args.compute_only:
        return {"idle": idle, **await guarded(asyncio.create_task(compute(monitor)), monitor)}
    profile = PROFILES[args.profile]
    start = await asyncio.to_thread(prepared, profile)
    vmm = await asyncio.to_thread(checkpoint_vmm) if profile.game == "slipstream" else None
    initial = comparison(None, None)
    if expected is not None:
        if expected.get("access", "library") != ("invited" if args.invited else "library"):
            raise host.Refused("previous trials used a different access path")
        if profile.game == "slipstream" and expected.get("checkpoint_vmm") != vmm:
            raise host.Refused("previous trials used a different checkpoint VMM")
        measured = initial | {"driver": idle["driver"], "assets": start}
        if any(expected.get(k) != v for k, v in measured.items() if k != "chromium"):
            raise host.Refused("previous trials used a different build or host")
        # A busier host can make a previously acceptable step unsafe.
        if idle["cpu_pct"] + projection["estimated"]["trial_cpu_pct"] >= capacity_step.CPU_LIMIT:
            raise host.Refused("insufficient CPU headroom for this step")
    rooms = []
    # Each library gets its own authentication, socket, shelf and owner.
    # Open them before enabling any worker so check_idle stays unconditional.
    stack = AsyncExitStack()
    try:
        if not args.invited:
            for _ in range(args.players):
                _, url, units, _ = await stack.enter_async_context(vm_demo.isolated([profile.game]))
                vm = units[profile.game]
                rooms.append((url, vm))
                monitor.units.add(vm.unit)

        async def run():
            result = await measure(
                stack, monitor, profile, rooms, invited=args.players if args.invited else 0
            )
            if args.pause_expiry:
                from tools.launcher.vm_service import RESUME_SECONDS

                await asyncio.sleep(RESUME_SECONDS + 3)
                if rooms[0][1].state()["phase"] != "paused":
                    raise host.Refused("VM left pause during spare expiry")
                result["paused_late"] = await resting(monitor, profile, "paused")
            return result

        result = await guarded(asyncio.create_task(run()), monitor)
    finally:
        try:
            async with asyncio.timeout(60):
                await stack.aclose()
        finally:
            await cleanup([vm for _, vm in rooms])
    build = comparison(result.pop("chromium"), idle["driver"])
    build["access"] = "invited" if args.invited else "library"
    build["assets"] = await asyncio.to_thread(prepared, profile)
    if start != build["assets"]:
        raise host.Refused("prepared assets changed during trial")
    if profile.game == "slipstream":
        if vmm != await asyncio.to_thread(checkpoint_vmm) or any(
            row["private_boot"] != (vmm is not None) for row in result["setup"]
        ):
            raise host.Refused("the prepared checkpoint changed disk mode")
        build["checkpoint_vmm"] = vmm
    if initial["launcher"] != build["launcher"]:
        raise host.Refused("launcher changed during trial")
    if expected is not None and expected != build:
        raise host.Refused("previous trials used a different build or viewer")
    return {"idle": idle, "build": build, **result}


async def hardware(args, scope):
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()

    def cancel_once():
        if not task.cancelling():
            task.cancel()

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        loop.add_signal_handler(sig, cancel_once)
    context = {}
    expected = plan = None
    try:
        if args.previous:
            expected, plan = capacity_step.read_step(PROFILES[args.profile], args.players, args.previous)
            context["projection"] = plan
            if plan["blocked"]:
                raise host.Refused("insufficient projected headroom")
        with host.exclusive(args.lock, args.wait):
            return {**context, **await trial(args, scope, expected=expected, projection=plan)}
    except host.Refused as exc:
        return {
            "source": "hardware",
            "capacity": None,
            "stopped": str(exc),
            "guard": getattr(exc, "sample", None),
            **context,
        }
    except (Exception, asyncio.CancelledError) as exc:
        # Browser and service errors may contain URLs and credentials.
        reason = type(exc).__name__
    return {"source": "hardware", "capacity": None, "stopped": reason}


def main():
    args = arguments()
    if args.hardware:
        group = Path("/proc/self/cgroup").read_text().strip().split("::")[1]
        scope = host.CGROUP / Path(group).relative_to("/")
        if not (scope.name.startswith("virtax-capacity-") and scope.name.endswith(".scope")):
            return subprocess.run(
                [
                    "systemd-run",
                    "--user",
                    "--scope",
                    "--quiet",
                    "--collect",
                    "--unit=virtax-capacity-" + secrets.token_hex(6),
                    "--property=MemoryHigh=6G",
                    "--property=MemoryMax=8G",
                    "--property=CPUQuota=1000%",
                    "--property=TasksMax=2048",
                    "--",
                    sys.executable,
                    "-m",
                    "tools.launcher.vm_capacity",
                    *sys.argv[1:],
                ]
            ).returncode
    os.umask(0o077)
    with args.out.open("x") if args.out else open(os.devnull, "w") as output:
        if args.hardware:
            result = asyncio.run(hardware(args, scope))
            result["trial"] = secrets.token_hex(10)
            if args.compute_only:
                result.update(source="compute-only", requested=0, players=[], capacity=None)
            else:
                result.update(profile=asdict(PROFILES[args.profile]), requested=args.players)
        elif args.previous:
            try:
                _, result = capacity_step.read_step(PROFILES[args.profile], args.players, args.previous)
            except host.Refused as exc:
                print(str(exc), file=sys.stderr)
                return 2
        elif args.curve:
            try:
                reports = [json.loads(f.read_text()) for f in args.curve]
            except (OSError, ValueError):
                print("A curve input is missing, incomplete or invalid JSON.", file=sys.stderr)
                return 2
            try:
                result = curve(PROFILES[args.profile], reports)
            except (KeyError, TypeError, AttributeError, ArithmeticError):
                print("Missing or invalid capacity evidence.", file=sys.stderr)
                return 2
            except ValueError as exc:
                print(exc, file=sys.stderr)
                return 2
        else:
            result = dry_run(PROFILES[args.profile], args.players)
        print(json.dumps(result, indent=2, allow_nan=False), file=output)
    print(
        json.dumps(
            {
                k: v
                for k, v in result.items()
                if k not in ("idle", "preloaded", "paused", "paused_late", "playing", "cost")
            }
        )
    )
    if result.get("source") == "projection":
        return 2 if result["blocked"] else 0
    if "stopped" in result:
        return 2
    return 0 if args.curve or args.compute_only else int(not result["passed"])


if __name__ == "__main__":
    raise SystemExit(main())
