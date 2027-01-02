"""One bounded, disposable VM at a time on a prepared GB10. No personal library."""

import argparse
import asyncio
import hashlib
import json
import logging
import platform
import re
import subprocess
import sys
import tempfile
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

from tools.launcher import accounts_fixture as fx
from tools.launcher import capacity_host as host
from tools.launcher import identity, players, server, vm_capacity, vm_demo
from tools.launcher.library import write
from tools.launcher.quality import STREAMS
from tools.launcher.standby import GAMES
from tools.stage import CHECKOUT, ROOT

from . import browser_fixture
from .access import Refused
from .benchmark import Invalid, score, summary, validate, worker
from .login import private_process
from .trial import bounded, finish, hardware, idle, supervise


async def release_player(vm, uid):
    # Only this throwaway account ever had access to this new unit. Keep
    # the normal player ownership check on every request, including cleanup.
    if vm.unit != identity.unit(uid, vm.game) or vm.state()["phase"] == "unavailable":
        raise host.Refused("unexpected player cleanup target")
    try:
        await vm_demo.release(vm)
    finally:
        if vm.directory.exists() and vm.state()["phase"] != "unavailable":
            child = await asyncio.create_subprocess_exec(
                "systemctl",
                "--user",
                "stop",
                vm.unit + ".service",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            async with asyncio.timeout(195):
                await child.wait()
        if vm.directory.exists():
            raise host.Refused("test player unit still present")


@asynccontextmanager
async def invited(game):
    # Stack scopes its startup sweep to its own temporary directory.
    with tempfile.TemporaryDirectory() as folder:
        stack = fx.Stack(Path(folder) / "s", max_vms=1)
        write(stack.config, {"computer": "Test host", "apps": [], "virtax_" + game: True})
        stack.settings = players.Settings(stack.origin, stack.issuer, fx.CLIENT, fx.SECRET, str(stack.ca))
        stack.capacity = players.Capacity(stack.settings)
        stack.standby = lambda uid, key: players.PlayerStandby(
            uid, key, stack.capacity, config=stack.config
        )
        vm = None
        try:
            await stack.start_provider()
            await stack.start()
            access = await browser_fixture.player(stack, game)
            uid = stack.accounts.users()[0]["id"]
            candidate = stack.standby(uid, game)
            if candidate.directory.exists():
                raise host.Refused("expected a new temporary player")
            idle()
            vm = candidate
            yield vm, {"player": asdict(access), "ca": str(stack.ca)}
            if vm.state().get("player") != uid or stack.accounts.resolve(access.token):
                raise Invalid("Player isolation or sign-out check failed")
        finally:
            try:
                await finish(stack.close())
            finally:
                if vm is not None:
                    await finish(release_player(vm, uid))


@asynccontextmanager
async def owner(game):
    units = {}
    try:
        async with vm_demo.isolated([game]) as (_, link, units, _):
            vm = units[game]
            if vm.directory.exists():
                raise host.Refused("expected a new temporary unit")
            yield vm, {"bookmark": link}
    finally:
        await finish(vm_capacity.cleanup(units.values()))


def active(vm, config):
    session = vm.state().get("session") or {}
    if (
        session.get("portable")
        or session.get("virtual") is not True
        or session.get("app") != config["game"]
        or session.get("height") != config["height"]
        or session.get("fps") != config["fps"]
    ):
        raise Invalid("Expected the selected disposable VM")
    details = session.get("machine") or {}
    if details.get("start") == "Clean graphics checkpoint" and details.get("privateBoot") is True:
        return "restored-private-boot"
    # Map only known start modes. Do not export arbitrary guest metadata.
    return {
        "Fresh boot · shaders compiled": "boot",
        "Clean graphics checkpoint": "restored",
        "Copy-on-write disk · 2 shader hits": "shared-disk",
        "Private disk copy · 2 shader hits": "private-copy",
    }.get(details.get("start"))


async def measure(config, login):
    original = server.bridge
    connections = []

    async def observe(ws, sid, settings, *, vm_socket):
        connections.append(dict(settings))
        return await original(ws, sid, settings, vm_socket=vm_socket)

    with patch.object(server, "bridge", observe):
        async with (invited if login else owner)(config["game"]) as (vm, credentials):
            # Both owner clients attach to an already prepared guest. The
            # additional login check exercises the client's cold-start path.
            async def play():
                async with asyncio.timeout(245):
                    if not login:
                        await vm.enable(
                            codec=config["codec"], fps=config["fps"], quality="balanced", keep=False
                        )
                        await vm_demo.wait_for(vm, "ready", 210)
                    record = await worker(config, **credentials)
                    start = active(vm, config)
                    validate(connections, config)
                    if not start:
                        raise Invalid("Unrecognized guest startup path")
                    return {"start": start, **score(record, config)}

            return await supervise(vm, play)


async def trial(job, login, lock, wait=0):
    async with hardware(lock, wait=wait) as counters:
        row = await measure(job, login)
        row["idle"] = counters
        return row


def assets(game):
    """Fingerprint private build products, including the selected worker helper."""
    from tools.launcher.windows_vm import runtime_path

    if game == "slipstream":
        folder = ROOT / ".build/slipstream"
        paths = [
            folder / name
            for name in ("game-1080", "flight.frag", "virgl/virtax-virgl", "virgl/libvirglrenderer.so.1")
        ]
        checkpoint_vmm = ROOT / ".build/slipstream-checkpoint/virtax-vmm"
        if checkpoint_vmm.is_file():
            paths.append(checkpoint_vmm)
        helper = "mesa_vm.py"
    else:
        folder = ROOT / ".build/venus-gamecast"
        paths = [
            runtime_path(),
            *(p for p in (folder / "gamecast-vmm", folder / "virtax-vmm") if p.is_file()),
        ]
        helper = "venus_vm.py"
    paths.append(CHECKOUT / "worker/gpu/tests" / helper)
    combined = hashlib.sha256()
    for path in paths:
        with path.open("rb") as data:
            combined.update(hashlib.file_digest(data, "sha256").digest())
    return combined.hexdigest()


def builds(game):
    """Compare code and local binaries without collecting paths or host names."""
    root = Path(__file__).resolve().parent
    client = hashlib.sha256()
    for path in sorted([*root.glob("*.py"), *root.glob("*.js"), root / ".build/media.so"]):
        client.update(path.name.encode())
        client.update(path.read_bytes())
    worker = subprocess.run(
        ["git", "-C", str(CHECKOUT), "rev-parse", "HEAD"], capture_output=True, timeout=5
    ).stdout.strip()
    if not re.fullmatch(rb"[0-9a-f]{40}", worker):
        raise host.Refused("expected a prepared worker checkout")
    signature = vm_capacity.comparison(None, None)
    del signature["chromium"], signature["driver"]
    if signature["worker_pin"] != worker.decode():
        raise host.Refused("use the worker revision pinned by this checkout")
    return {
        **signature,
        "worker_head": worker.decode(),
        "assets": assets(game),
        "client": client.hexdigest(),
        "python": platform.python_version(),
    }


def check_match(before, report, row):
    if before != report["builds"]:
        raise Invalid("Launcher, worker or client changed during comparison")
    for other in report["runs"]:
        if row["start"] != other["start"]:
            raise Invalid("Guest startup changed during comparison")
        if row["idle"]["driver"] != other["idle"]["driver"]:
            raise Invalid("GPU driver changed during comparison")
        if other["client"] != row["client"]:
            continue
        for name in ("backend", "renderer", "chromium"):
            if row.get(name) != other.get(name):
                raise Invalid("Viewer build or rendering path changed during comparison")


async def run(args, output):
    config = dict(
        codec="h264-52" if args.codec == "h264" else args.codec,
        height=GAMES[args.game].height,
        fps=args.fps,
        game=args.game,
        decoder="cuda" if args.gpu else "cpu",
        gpu=args.gpu,
        samples=args.samples,
        hits=args.hits,
        replay=False,
        colors=False,
    )
    report = {
        "architecture": platform.machine(),
        "builds": await asyncio.to_thread(builds, args.game),
        "config": config,
        "path": "invited" if args.login else "owner",
        "expected_runs": args.rounds * (1 if args.login else 2),
        "target_mbps": STREAMS[config["height"]][args.fps]["balanced"],
        "runs": [],
    }
    for i in range(args.rounds):
        order = ("native", "chromium") if i % 2 == 0 else ("chromium", "native")
        for client in ("native",) if args.login else order:
            row = await trial({**config, "client": client}, args.login, args.lock, args.wait)
            check_match(await asyncio.to_thread(builds, args.game), report, row)
            report["runs"].append(row)
            report["complete"] = len(report["runs"]) == report["expected_runs"]
            report["summary"] = summary(report["runs"])
            output.seek(0)
            json.dump(report, output, allow_nan=False)
            output.truncate()
            output.flush()
            print(args.game, i + 1, client, row["frames"], "frames", row["fps"], "fps", flush=True)
    print(json.dumps(report["summary"], indent=2))


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", type=Path, required=True, help="Existing hardware coordination file")
    parser.add_argument(
        "--wait", type=int, default=0, help="Seconds to wait for the lock and transient host load per trial"
    )
    parser.add_argument("--out", type=Path, required=True, help="New file for anonymous measurements")
    parser.add_argument("--game", choices=GAMES, default="slipstream")
    parser.add_argument("--codec", choices=["av1-10", "av1", "h264"], default="av1")
    parser.add_argument("--gpu", action="store_true", help="Decode and draw on the GPU in both viewers")
    parser.add_argument("--fps", type=int, choices=[60, 120], default=60)
    parser.add_argument("--samples", type=int, default=64)
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--hits", type=int, default=0, help="Extra Range audio check after the timing run")
    parser.add_argument("--login", action="store_true", help="One native test player over verified HTTPS")
    args = parser.parse_args(argv)
    if not 0 <= args.wait <= 900:
        parser.error("Lock wait must be between 0 and 900 seconds")
    if not 0 <= args.hits <= 32 or (args.hits and args.game != "range"):
        parser.error("Use 0 to 32 hits with Vector Range only")
    if args.gpu and args.hits:
        parser.error("The hit check samples the software picture")
    if args.login and args.rounds != 1:
        parser.error("The sign-in check runs once")
    if not 1 <= args.rounds <= 8 or not 4 <= args.samples <= 128 or args.samples % 2:
        parser.error("Use 1 to 8 rounds with an even number of inputs from 4 to 128")
    return args


def main():
    private_process()
    args = arguments()
    logging.disable(logging.CRITICAL)
    try:
        if not args.lock.is_file() or args.lock.resolve() == args.out.resolve():
            raise host.Refused("provide an existing lock and a separate new output path")
        with args.out.open("x") as output:
            asyncio.run(bounded(run(args, output)))
        return 0
    except (host.Refused, Refused, Invalid) as exc:
        print(str(exc), file=sys.stderr)
    except (KeyboardInterrupt, asyncio.CancelledError):
        return 130
    except Exception as exc:
        # Library errors can include private URLs, authentication or unit names.
        print("Trial failed", type(exc).__name__, file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
