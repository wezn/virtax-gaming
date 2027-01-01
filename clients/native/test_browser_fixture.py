"""Browser test isolation. Real Chromium and NSS run only in the opt-in demo."""

import asyncio
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from . import browser_fixture as fx
from .access import Refused


def harness(monkeypatch):
    run = []
    starts = []
    browser = SimpleNamespace(close=AsyncMock())

    async def launch(**kwargs):
        starts.append(kwargs)
        return browser

    @asynccontextmanager
    async def playwright():
        yield SimpleNamespace(chromium=SimpleNamespace(launch=launch))

    def invoke(command, **kwargs):
        run.append((command, kwargs))

    monkeypatch.setattr(fx, "async_playwright", playwright)
    monkeypatch.setattr(fx.subprocess, "run", invoke)
    monkeypatch.setattr(fx.shutil, "which", lambda _: "/usr/bin/certutil")
    monkeypatch.setenv("DUMMY_PRIVATE_TEST_VARIABLE", "unavailable")
    return starts, run, browser


async def test_trust_database_is_new_and_removed_even_on_failure(monkeypatch):
    starts, commands, instance = harness(monkeypatch)
    with pytest.raises(RuntimeError):
        async with fx.browser(ca="test-ca.pem"):
            options = starts[0]
            assert options["chromium_sandbox"] is True
            assert options["args"] == fx.SOFTWARE
            assert "DUMMY_PRIVATE_TEST_VARIABLE" not in options["env"]
            root = Path(options["env"]["HOME"])
            assert (
                await asyncio.to_thread(root.is_dir)
                and (await asyncio.to_thread(root.stat)).st_mode & 0o077 == 0
            )
            assert [args[3] for args, _ in commands] == ["-N", "-A", "-N", "-A"]
            for args, kwargs in commands:
                store = Path(args[2].removeprefix("sql:"))
                assert store.is_relative_to(root) and await asyncio.to_thread(store.is_dir)
                assert kwargs["stdin"] == subprocess.DEVNULL
                assert kwargs["env"] == options["env"]
            raise RuntimeError
    instance.close.assert_awaited_once()
    assert not await asyncio.to_thread(root.exists)


async def test_no_ca_change_for_replay(monkeypatch):
    starts, commands, _ = harness(monkeypatch)
    async with fx.browser():
        assert not commands and starts[0]["chromium_sandbox"]


async def test_missing_certutil_does_not_launch_browser(monkeypatch):
    starts, _, _ = harness(monkeypatch)
    monkeypatch.setattr(fx.shutil, "which", lambda _: None)
    with pytest.raises(Refused, match="libnss3-tools"):
        async with fx.browser(ca="test-ca.pem"):
            pytest.fail()
    assert not starts
