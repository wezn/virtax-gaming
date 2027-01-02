"""Fresh sandboxed Chromium profiles for disposable loopback tests only."""

import asyncio
import os
import shutil
import subprocess
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

from playwright.async_api import Error, async_playwright

from tools.launcher.library_fixture import SOFTWARE

from .access import Gateway, Refused
from .login import account_session

# A headless shell draws on the CPU unless asked. The desktop probe uses the same flags.
NVIDIA = [
    "--enable-gpu",
    "--use-gl=angle",
    "--use-angle=vulkan",
    "--enable-features=Vulkan",
    "--disable-vulkan-surface",
]


async def accelerated(instance):
    """Refuse a browser that quietly fell back to drawing on the CPU."""
    session = await instance.new_browser_cdp_session()
    gpu = (await session.send("SystemInfo.getInfo"))["gpu"]
    await session.detach()
    if (
        "NVIDIA" not in gpu["auxAttributes"].get("glRenderer", "")
        or gpu["featureStatus"].get("2d_canvas") != "enabled"
    ):
        raise Refused("Chromium has no accelerated NVIDIA canvas here.")


def install_test_ca(home, env, ca):
    certutil = shutil.which("certutil")
    if not certutil:
        raise Refused("Install libnss3-tools for the browser sign-in test.")
    # Chromium builds use one of these NSS directories. Both databases
    # must be new and private. The CA file contains only a public certificate.
    for database in (home / ".pki/nssdb", home / ".local/share/pki/nssdb"):
        database.mkdir(parents=True, mode=0o700)
        for command in (["-N", "--empty-password"], ["-A", "-n", "Test CA", "-t", "C,,", "-i", str(ca)]):
            subprocess.run(
                [certutil, "-d", "sql:" + str(database), *command],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                check=True,
                env=env,
                timeout=5,
            )


@asynccontextmanager
async def browser(*, ca=None, gpu=False):
    # In particular never add a test CA to a user's NSS database. Use a new
    # home as well as Playwright's disposable profile even for plain replays.
    executable = os.environ.get("VIRTAX_TEST_CHROMIUM")
    if executable is not None and not os.path.isabs(executable):
        raise Refused("Use an absolute path to a trusted Chromium executable.")
    with tempfile.TemporaryDirectory() as folder:
        env = dict(
            HOME=folder,
            XDG_CONFIG_HOME=folder + "/.config",
            XDG_CACHE_HOME=folder + "/.cache",
            XDG_DATA_HOME=folder + "/.local/share",
            PATH=os.defpath,
            LANG="C.UTF-8",
        )
        if gpu:
            env["VK_DRIVER_FILES"] = "/usr/share/vulkan/icd.d/nvidia_icd.json"
        if ca:
            await asyncio.to_thread(install_test_ca, Path(folder), env, ca)
        async with async_playwright() as pw:
            instance = await pw.chromium.launch(
                chromium_sandbox=True,
                executable_path=executable,
                args=NVIDIA if gpu else SOFTWARE,
                env=env,
            )
            try:
                if gpu:
                    await accelerated(instance)
                yield instance
            finally:
                await instance.close()


async def player(stack, game):
    """An invitation followed by a fresh sign-in on the actual account page."""
    try:
        async with browser() as untrusted:
            page = await untrusted.new_page()
            try:
                await page.goto(stack.origin + "/signin", timeout=5000)
            except Error as exc:
                if "ERR_CERT_AUTHORITY_INVALID" not in str(exc):
                    raise
            else:
                raise Refused("The test server was trusted without its CA.")
        async with browser(ca=stack.ca) as trusted:
            for invite in (True, False):
                context = await trusted.new_context(accept_downloads=False)
                try:
                    page = await context.new_page()
                    page.set_default_timeout(8000)
                    address = stack.invite_url(stack.invite([game])) if invite else stack.origin + "/signin"
                    await page.goto(address)
                    await page.locator("#start").click()
                    await page.locator("#as-alice").click()
                    access = await account_session(page, stack.origin, wait_ms=8000)
                    # Let the library complete its initial requests before
                    # we close the context or sign this session out.
                    await page.locator(".account").wait_for(state="visible")
                    await page.locator("#notice").wait_for(state="hidden")
                    if not invite:
                        return access
                    async with Gateway(access, ca=stack.ca) as api:
                        if list(await api.games("av1", 60, "balanced")) != [game]:
                            raise Refused("Unexpected game grant.")
                finally:
                    await context.close()
    except (Error, OSError, subprocess.SubprocessError):
        # Never print a navigation, Playwright log or callback URL.
        raise Refused("Check the sandboxed test browser and temporary NSS certificate store.") from None
