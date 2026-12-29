"""Run the same native game as the hardware path in headless Mesa."""

import pytest

from serve.preview import Preview
from serve.room import Studio


@pytest.fixture
async def studio():
    async with Preview(fast=True) as engine:
        host = Studio(engine)
        await host.boot()
        yield host
        await host.end()
        await host.source.close()
        await engine.discard(host.begin)
        assert not engine.machines and not engine.points


@pytest.fixture
async def room(studio):
    await studio.command(studio.secret, {"op": "share"})
    return studio.room
