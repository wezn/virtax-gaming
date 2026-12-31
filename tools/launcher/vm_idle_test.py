"""Exercise the real idle timers on a prepared host with a disposable library."""

import argparse
import asyncio
import time
from contextlib import suppress
from pathlib import Path

from playwright.async_api import expect

from tools.launcher import vm_test
from tools.launcher.vm_service import IDLE_SECONDS, RESUME_SECONDS


async def encoder_group(vm):
    """Inspect only this test unit's encoder names, without reading command lines."""
    process = await asyncio.create_subprocess_exec(
        "systemctl",
        "--user",
        "show",
        "--property=ControlGroup",
        "--value",
        f"{vm.unit}.service",
        stdout=asyncio.subprocess.PIPE,
    )
    stdout, _ = await process.communicate()
    group = Path(stdout.decode().strip())
    assert not process.returncode and group.name == vm.unit + ".service"
    return Path("/sys/fs/cgroup", group.relative_to("/"), "cgroup.procs")


def encoders(group):
    result = set()
    for pid in group.read_text().split():
        with suppress(FileNotFoundError, ProcessLookupError):
            if Path("/proc", pid, "comm").read_text().strip() == "ffmpeg":
                result.add(pid)
    return result


async def run(*, expiry=False):
    async with vm_test.library(["range", "slipstream"]) as (browser, url, units):
        page = await browser.new_page(viewport={"width": 1440, "height": 910})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        await page.goto(url)
        await page.locator("#vmTab").click()
        played, unused = units["range"], units["slipstream"]
        # The second click must work while the first request is in flight.
        await page.evaluate("""() => {
            for (const button of document.querySelectorAll('.game .standby')) button.click()
        }""")
        await expect(page.locator('.game .standby[aria-pressed="true"]')).to_have_count(2, timeout=9000)
        await asyncio.gather(*(vm_test.wait_for(vm, "ready", 210) for vm in units.values()))
        expires = unused.state()["expires"]
        assert abs(expires - time.time() - IDLE_SECONDS) < 120
        if expiry:
            deadline = time.strftime("%H:%M:%S UTC", time.gmtime(expires))
            print(f"Both VMs ready. Leaving {unused.spec.name} unused until {deadline}.", flush=True)
        group = await encoder_group(played)
        assert len(encoders(group)) == 1
        await page.locator(".game[data-id=range] .card").click()
        stats = page.locator("#stats")
        await expect(stats).to_contain_text("fps", timeout=15000)
        session = played.state()["session"]["sid"]
        score = "document.querySelector('canvas').getContext('2d').getImageData(690,75,1,1).data[1] > 160"
        assert not await page.evaluate(score)
        await page.locator("canvas").click()
        async with asyncio.timeout(5):
            while not await page.evaluate(score):
                await page.wait_for_timeout(40)
        active = encoders(group)
        assert len(active) == 1
        await page.locator("#leave").click()
        await vm_test.wait_for(played, "paused")
        paused = time.monotonic()
        async with asyncio.timeout(10):
            while not (spare := encoders(group)) or active & spare:
                assert played.state()["phase"] == "paused"
                await asyncio.sleep(0.1)
        assert len(spare) == 1
        await page.close()
        async with asyncio.timeout(RESUME_SECONDS + 15):
            while encoders(group):
                assert played.state()["phase"] == "paused"
                await asyncio.sleep(0.25)
        elapsed = time.monotonic() - paused
        assert elapsed >= RESUME_SECONDS - 1
        print(f"Spare encoder released after {elapsed:.1f} s. The played VM is paused.", flush=True)
        assert unused.state()["phase"] == "ready"
        if expiry:
            async with asyncio.timeout(IDLE_SECONDS + 45):
                while unused.state()["phase"] == "ready":
                    assert played.state()["phase"] == "paused" and not encoders(group)
                    await asyncio.sleep(2)
                await vm_test.wait_for(unused, "off", 35)
            offset = time.time() - expires
            assert -1 <= offset < 40
            assert played.state()["phase"] == "paused" and not encoders(group)
            print(
                f"Unused VM off at {offset:+.1f} s from expiry. The played VM is still paused.", flush=True
            )
        page = await browser.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        await page.goto(url)
        await expect(page.locator("#now small")).to_have_text("Paused in your VM")
        await page.locator("#resume").click()
        await expect(page.locator("#stats")).to_contain_text("fps", timeout=15000)
        assert await page.evaluate(score)
        assert played.state()["session"]["sid"] == session and len(encoders(group)) == 1
        await vm_test.shooting(page)
        assert not errors, errors
        print("A new browser resumed the same score and received a response from the guest.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expiry", action="store_true", help="Also wait for the 30-minute VM timeout")
    asyncio.run(run(expiry=parser.parse_args().expiry))
