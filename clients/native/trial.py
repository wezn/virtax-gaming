"""Safety boundary shared by the optional, single-client GB10 trials."""

import asyncio
import signal
from contextlib import asynccontextmanager

from tools.launcher import capacity_host as host
from tools.launcher import identity, vm_demo


def idle():
    try:
        vm_demo.check_idle()
    except RuntimeError as exc:
        raise host.Refused("another game or reservation is active") from exc


def sample(before, *, start=False):
    data, _ = host.host_sample()
    busy, total = host.cpu()
    data["cpu_pct"] = round(100 * (busy - before[0]) / max(1, total - before[1]), 2)
    host.check(data, idle=start)
    return data


@asynccontextmanager
async def hardware(lock, *, wait=0):
    # Each attempt re-opens and verifies the existing file and checks for
    # active games under the exclusive flock. No work has started on a retry.
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait
    remaining = wait
    retries = 0
    while True:
        with host.exclusive(lock, wait=remaining):
            before = host.cpu()
            await asyncio.sleep(0.5)
            try:
                data = sample(before, start=True)
            except host.Refused as exc:
                # Only transient load at admission. Do not repeat a started
                # trial, a failed cleanup or a refusal for a player or limits.
                if str(exc) not in ("CPU pressure", "host load", "GPU busy", "video engine busy"):
                    raise
                if deadline - loop.time() < 6:
                    raise
            else:
                idle()
                if retries:
                    data["load_retries"] = retries
                try:
                    yield data
                finally:
                    idle()
                return
        # Leave the lock free for other users and rejoin at the back.
        retries += 1
        await asyncio.sleep(5)
        remaining = int(deadline - loop.time())
        if remaining < 1:
            raise host.Refused("hardware wait expired")


async def finish(cleanup):
    """A termination request arriving during teardown must not release the lock early."""
    work = asyncio.create_task(cleanup)
    try:
        await asyncio.shield(work)
    except asyncio.CancelledError:
        await work
        raise


def check_others(vm):
    if vm is None:  # A synthetic renderer trial owns no VM.
        idle()
        return
    # A test login is a real, random player unit. Check just the presence
    # of the other runtime directories, without opening anyone's state file.
    runtime = vm_demo.RUNTIME
    if (
        (vm_demo.PLAY / "current.json").exists()
        or any((runtime / f"virtax-{game}").is_dir() for game in vm_demo.GAMES)
        or any(runtime.glob("virtax-win-*/"))
        or any(runtime.glob("virtax-vm-*/"))
        or any(p.name != vm.unit for p in runtime.glob(f"{identity.PREFIX}*/"))
        or vm_demo.other_disposable_active({vm.unit})
    ):
        raise host.Refused("another game or reservation started")


async def supervise(vm, work):
    """Cancel only our own work if a player arrives or the host loses headroom."""
    check_others(vm)
    before = host.cpu()
    task = asyncio.create_task(work())
    try:
        while not task.done():
            done, _ = await asyncio.wait([task], timeout=1)
            check_others(vm)
            if not done:
                await finish(asyncio.to_thread(sample, before))
                before = host.cpu()
        return await task
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def bounded(job):
    """Stop work on the first termination request. Let cleanup finish under the lock."""
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()

    def cancel():
        if not task.cancelling():
            task.cancel()

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        loop.add_signal_handler(sig, cancel)
    try:
        return await job
    finally:
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            loop.remove_signal_handler(sig)
