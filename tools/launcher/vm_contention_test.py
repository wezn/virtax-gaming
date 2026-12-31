"""Measure Vector Range while a second CUDA context competes for the same GPU.

Opt-in, single-GPU test for an otherwise idle host. Only run one test at a
time. Uses the same browser, isolated worker and key checks as vm_bench.
"""

import argparse
import asyncio
import json
import statistics
from contextlib import asynccontextmanager
from pathlib import Path

from tools.launcher import vm_bench, vm_demo, vm_test

# Short and long kernels, each submitted in small batches. Throughput is
# comparable only between trials with the same parameters and device.
LOADS = ((11000, 5), (17500, 4), (5000, 6), (2500, 4))


async def stop(child):
    if child.returncode is None:
        child.terminate()
    try:
        async with asyncio.timeout(5):
            await child.wait()
    except TimeoutError:
        child.kill()
        await child.wait()
        raise


def check_host():
    if vm_demo.personal_game_active():
        raise RuntimeError("A personal game is open. Stopping the GPU load test.")


async def guard(child, monitor):
    # A desktop game may start while an isolated test VM is booting or
    # playing. Stop the competing CUDA job as soon as that happens.
    while True:
        check_host()
        if child.returncode is not None or monitor.returncode is not None:
            raise RuntimeError("GPU job or monitor stopped early")
        await asyncio.sleep(0.25)


@asynccontextmanager
async def compete(binary, iterations, batch):
    check_host()
    stats = {"iterations": iterations, "batch": batch}
    child = await asyncio.create_subprocess_exec(
        binary, str(iterations), str(batch), stdout=asyncio.subprocess.PIPE
    )
    try:
        async with asyncio.timeout(12):
            if await child.stdout.readline() != b"ready\n":
                raise RuntimeError("CUDA job did not start")
        monitor = await asyncio.create_subprocess_exec(
            "nvidia-smi",
            "--id=0",
            "--loop-ms=500",
            "--format=csv,nounits,noheader",
            "--query-gpu=utilization.gpu,clocks.current.sm,temperature.gpu",
            stdout=asyncio.subprocess.PIPE,
        )
        try:
            async with asyncio.TaskGroup() as tasks:
                watch = tasks.create_task(guard(child, monitor))
                try:
                    await asyncio.sleep(1)
                    yield stats
                    check_host()
                finally:
                    watch.cancel()
        finally:
            await stop(monitor)
    finally:
        await stop(child)
    if child.returncode:
        raise RuntimeError("GPU job timed out or failed")
    count, seconds = (await child.stdout.read()).split()
    stats.update(
        kernels=int(count), seconds=float(seconds), kernels_per_s=round(int(count) / float(seconds), 1)
    )
    rows = [list(map(int, line.split(b","))) for line in (await monitor.stdout.read()).splitlines()]
    utilization, clocks, temps = zip(*rows, strict=True)
    stats.update(
        busy_pct=statistics.median(utilization),
        sm_mhz=statistics.median(clocks),
        max_temp_c=max(temps),
        monitor_samples=len(rows),
    )


async def run(args):
    bench = vm_bench.arguments(["--game", "range", "--fps", "120", "--samples", str(args.samples)])
    async with vm_test.library(["range"]) as (browser, url, units):
        vm = units["range"]
        report = {"chromium": browser.version, "fps": bench.fps, "quality": bench.quality, "runs": []}
        await vm.enable(fps=bench.fps)
        loads = LOADS[::-1] if args.reverse else LOADS
        for i, load in enumerate(loads):
            await vm_test.wait_for(vm, "ready", 210)
            async with compete(args.binary, *load) as job:
                result = await vm_bench.trial(browser, url, vm, bench)
            report["runs"].append({"load": job, **result})
            report["summary"] = vm_bench.aggregate(report["runs"])
            args.out.write_text(json.dumps(report, indent=2) + "\n")
            print(job, result["input_ms"], result["canvas_fps"], "fps", flush=True)
            if i + 1 < len(loads):
                await vm.end(vm.state()["session"]["sid"])
        print(report["summary"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True, help="Built tools/windows/gpu_load.cu")
    parser.add_argument("--samples", type=int, default=72)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--reverse", action="store_true", help="Reverse the order of the workloads")
    asyncio.run(run(parser.parse_args()))
