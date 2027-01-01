"""A two-VM isolation exercise. Only the first disposable service may be interrupted."""

import asyncio
import os
import re
import signal
import time

from tools.launcher import capacity_host as host
from tools.launcher import vm_demo
from tools.launcher.capacity import WINDOW_MS, schedule, score

TARGETS = {"encoder": "ffmpeg", "guest": "virtax-vmm"}


def interrupt(vm, monitor, session, fault):
    """Signal a pinned process in the first test unit, never a PID supplied by a caller."""
    if (
        os.geteuid() == 0
        or vm.owner_pid != os.getpid()
        or vm.player is not None
        or vm.game not in ("range", "slipstream")
        or vm.directory != vm_demo.RUNTIME / vm.unit
        or not re.fullmatch(rf"virtax-{vm.game}-test-[0-9a-f]{{10}}", vm.unit)
        or vm.unit not in monitor.units
        or len(monitor.groups) != 2
        or monitor.groups[0] == monitor.groups[1]
    ):
        raise host.Refused("expected two owned disposable units")
    group = monitor.groups[0]
    if group.name != vm.unit + ".service" or fault not in TARGETS:
        raise host.Refused("unexpected fault target")
    name = TARGETS[fault]
    pinned = (monitor.instances if fault == "guest" else monitor.encoders)[group]

    def verify():
        state = vm.state()
        if (
            state["phase"] != "playing"
            or state["session"]["sid"] != session
            or len(pinned) != 1
            or host.processes(group, name) != pinned
        ):
            raise host.Refused("disposable process or session changed")

    verify()
    descriptor = os.pidfd_open(next(iter(pinned)))
    try:
        # The original task might have exited between discovery and pidfd_open.
        verify()
        signal.pidfd_send_signal(descriptor, signal.SIGTERM)
    finally:
        os.close(descriptor)


async def audio_counts(first, peer):
    return tuple(await asyncio.gather(*(p.evaluate("capacityAudioCount()") for p in (first, peer))))


async def first_shot(first, peer):
    """Only a hit in the addressed Range may break digital silence."""
    before = await audio_counts(first, peer)
    await first.evaluate("capacityShot()")
    await first.wait_for_function("n => capacityAudioCount() > n", arg=before[0], timeout=2000)
    await asyncio.sleep(0.35)
    after = await audio_counts(first, peer)
    if after[0] <= before[0] or after[1] != before[1]:
        raise host.Refused("first shot audio was not isolated")
    return before, after


async def exercise(fault, profile, rooms, playing, sessions, monitor):
    victim, peer = (vm for _, vm in rooms)
    (first, _), (page, errors) = playing
    target, survivor = monitor.groups
    # The first player takes a single center shot. The other player's
    # first shot then arrives in the normal timed workload.
    audio = await first_shot(first, page) if profile.game == "range" else None
    epoch = time.time() * 1000 + 1500
    trace = asyncio.create_task(
        page.evaluate(
            "args => measureCapacity(args)",
            {"epoch": epoch, "duration": WINDOW_MS, "schedule": schedule(1)},
        )
    )
    try:
        # The survivor's normal twenty seconds include the fault and its aftermath.
        await asyncio.sleep(4.5)
        if trace.done():
            raise host.Refused("peer stopped before the interruption")
        now = await audio_counts(first, page)
        if audio:
            before, after = audio
            if now[0] != after[0] or now[1] <= after[1]:
                raise host.Refused("peer shot audio was not isolated")
            packets = [
                [last[i] - start[i] for i in range(2)] for start, last in ((before, after), (after, now))
            ]
        else:
            # Slipstream has no audio stream. Any sound on either connection
            # would violate the isolation contract even before the fault.
            if any(now):
                raise host.Refused("unexpected audio on a silent flight")
            packets = [list(now)]
        state = victim.state()
        if state["phase"] != "playing" or state["session"]["sid"] != sessions[0]:
            raise host.Refused("victim stopped before the interruption")
        if fault == "viewer":
            await first.close()
        else:
            # The interrupted service may exit completely. Continue monitoring
            # its resource use until its cgroup disappears.
            monitor.retiring.add(target)
            await asyncio.to_thread(interrupt, victim, monitor, sessions[0], fault)
        observed = set()
        while not trace.done():
            observed.add(victim.state()["phase"])
            await asyncio.wait([trace], timeout=0.1)
        data = await trace
        data["errors"] += len(errors)
        evidence = score(profile, 1, data)
        for field in ("motion", "buttons", "audioPackets", "errors"):
            evidence[field] = data[field]
        state = peer.state()
        same_session = state["phase"] == "playing" and state["session"]["sid"] == sessions[1]
        try:
            same_vm = host.processes(survivor, "virtax-vmm") == monitor.instances[survivor]
            same_encoder = host.video_process(survivor, profile) == monitor.encoders[survivor]
        except (host.Refused, FileNotFoundError, ProcessLookupError):
            same_vm = same_encoder = False
        if not (same_session and same_vm and same_encoder):
            evidence["failures"].append("peer VM, encoder or session changed")
        audio_ok = bool(data["audioPackets"]) == (profile.game == "range")
        if not audio_ok:
            evidence["failures"].append("missing peer audio" if audio else "unexpected peer audio")
        await page.close()
        if same_session:
            await vm_demo.wait_for(peer, "paused", 10)
        end = victim.state()
        observed.add(end["phase"])
        if fault == "viewer":
            confirmed = (
                end["phase"] == "paused"
                and end["session"]["sid"] == sessions[0]
                and host.processes(target, "virtax-vmm") == monitor.instances[target]
            )
        else:
            previous = monitor.instances if fault == "guest" else monitor.encoders
            confirmed = not target.exists() or not (
                host.processes(target, TARGETS[fault]) & previous[target]
            )
            if fault == "guest":
                # These are one-off VMs. A dead guest must never remain
                # advertised as a playable or resumable session.
                confirmed = confirmed and end["phase"] in {"off", "failed", "releasing"}
        return {
            "fault": fault,
            "audio_packets": packets,
            "confirmed": confirmed,
            "isolated_audio": audio_ok,
            "phases": sorted(observed),
            "last_phase": end["phase"],
            "survivor": evidence,
            "passed": confirmed and not evidence["failures"],
            "capacity": None,
        }
    finally:
        if not trace.done():
            trace.cancel()
        await asyncio.gather(trace, return_exceptions=True)
