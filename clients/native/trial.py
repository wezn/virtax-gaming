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
    # Exclusive opens the existing regular file without creating or replacing
    # it, takes an exclusive flock, verifies the inode and calls check_idle.
    with host.exclusive(lock, wait=wait):
        before = host.cpu()
        await asyncio.sleep(0.5)
        data = sample(before, start=True)
        idle()
        # Only aggregate counters may leave this scope. The caller must
        # finish child and unit teardown before returning or raising.
        try:
            yield data
        finally:
            idle()


async def finish(cleanup):
    """A termination request arriving during teardown must not release the lock early."""
    work = asyncio.create_task(cleanup)
    try:
        await asyncio.shield(work)
    except asyncio.CancelledError:
        await work
        raise


def check_others(vm):
    # A test login is a real, random player unit. Check just the presence
    # of the other runtime directories, without opening anyone's state file.
    runtime = vm_demo.RUNTIME
    if (
        (vm_demo.PLAY / "current.json").exists()
        or any((runtime / f"virtax-{game}").is_dir() for game in vm_demo.GAMES)
        or any(runtime.glob("virtax-win-*/"))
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
