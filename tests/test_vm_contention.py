"""The optional CUDA benchmark must yield to personal games and reap its children."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from tools.launcher import vm_contention_test as contention


async def test_busy_host_never_starts_the_load(monkeypatch):
    monkeypatch.setattr(contention.vm_demo, "personal_game_active", lambda: True)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch := AsyncMock())
    with pytest.raises(RuntimeError, match="personal game"):
        async with contention.compete("load", 11000, 5):
            pytest.fail("started a load during play")
    launch.assert_not_awaited()


def process(output):
    child = SimpleNamespace(
        stdout=asyncio.StreamReader(),
        returncode=None,
        wait=AsyncMock(return_value=0),
    )
    child.stdout.feed_data(output)
    child.stdout.feed_eof()
    child.terminate = Mock(side_effect=lambda: setattr(child, "returncode", 0))
    return child


async def test_starting_a_game_releases_both_processes(monkeypatch):
    job = process(b"ready\n")
    monitor = process(b"")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(side_effect=(job, monitor)))
    monkeypatch.setattr(contention.vm_demo, "personal_game_active", Mock(side_effect=(False, True)))
    with pytest.raises(ExceptionGroup) as error:
        async with contention.compete("load", 11000, 5):
            pytest.fail("continued running while the desktop is active")
    assert "personal game" in str(error.value.exceptions[0])
    for child in (job, monitor):
        child.terminate.assert_called_once_with()
        child.wait.assert_awaited_once()


async def test_job_records_work_and_temperature(monkeypatch):
    job = process(b"ready\n450 2.000000\n")
    monitor = process(b"93, 1680, 57\n95, 1700, 59\n")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(side_effect=(job, monitor)))
    monkeypatch.setattr(contention.vm_demo, "personal_game_active", lambda: False)
    async with contention.compete("load", 11000, 5) as stats:
        assert stats == {"iterations": 11000, "batch": 5}
    assert stats["kernels_per_s"] == 225 and stats["busy_pct"] == 94
    assert stats["sm_mhz"] == 1690 and stats["max_temp_c"] == 59 and stats["monitor_samples"] == 2
    assert job.returncode == monitor.returncode == 0
