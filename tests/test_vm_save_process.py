"""Lose a real disposable player server in mid-stream. The guest is simulated."""

import asyncio

from tools.launcher import accounts_fixture as fx
from tools.launcher import vm_demo, vm_save_test
from tools.launcher.library import write


async def test_lost_player_process_keeps_the_same_session_and_guest():
    game = "slipstream"
    async with fx.stack(b"frame") as stack, fx.Browser(stack) as viewer:
        write(stack.config, {"apps": [], "virtax_slipstream": True})
        assert (await viewer.sign_in("alice", invite=stack.invite([game])))[0] in (302, 303)
        status, info, original = await viewer.launch(game, 720)
        assert status == 200 and await fx.frame(original)
        sid = info["session"]["sid"]
        owner = (await (await viewer.refresh()).json())["player"]
        vm = stack.standby(owner, game)
        room, task = stack.rooms[owner, game]
        await original.close()
        await vm_demo.wait_for(vm, "paused", seconds=4)
        await stack.stop()
        async with vm_save_test.disposable_server(stack, vm):
            assert (await (await viewer.refresh()).json())["player"] == owner
            assert (await viewer.library())[1]["session"]["sid"] == sid
            stream = await viewer.stream(sid)
            assert await fx.frame(stream) and room.phase == "playing"
        async with asyncio.timeout(5):
            assert await fx.frame(stream) is None
            await stream.close()
            await vm_demo.wait_for(vm, "paused")
        assert not task.done() and room.machine.streams == 2
        await stack.start()
        assert (await viewer.library())[1]["session"]["sid"] == sid
        again = await viewer.stream(sid)
        try:
            assert await fx.frame(again) and room.machine.streams == 3
        finally:
            await again.close()
