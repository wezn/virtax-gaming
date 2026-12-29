"""A loopback-only application link for the Caddy rehearsal. No changes to host networking."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress

DELAY_MS = 40
MBPS = 10


async def transfer(reader, writer):
    """Delay bytes in flight once, and serialize each direction at a fixed rate per connection."""
    queue = asyncio.Queue(maxsize=32)
    clock = asyncio.get_running_loop().time

    async def receive():
        available = clock()
        while data := await reader.read(16 * 1024):
            available = max(available, clock()) + len(data) * 8 / (MBPS * 1_000_000)
            await queue.put((available + DELAY_MS / 1000, data))
        await queue.put(None)

    async with asyncio.TaskGroup() as group:
        group.create_task(receive())
        while item := await queue.get():
            arrival, data = item
            await asyncio.sleep(max(0, arrival - clock()))
            writer.write(data)
            await writer.drain()


@contextmanager
def viewer_link(viewer, *, constrained):
    """Put the test relay between Caddy and the disposable viewer service only."""
    if not constrained:
        yield viewer, None
        return
    clients = set()

    async def forward(reader, downstream):
        client = asyncio.current_task()
        clients.add(client)
        upstream = None
        tasks = []
        try:
            response, upstream = await asyncio.open_connection("127.0.0.1", viewer)
            tasks = [
                asyncio.create_task(transfer(reader, upstream)),
                asyncio.create_task(transfer(response, downstream)),
            ]
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        except* OSError:
            pass  # A browser or Caddy closed its socket.
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            for writer in (downstream, upstream):
                if writer:
                    writer.close()
                    with suppress(OSError):
                        await writer.wait_closed()
            clients.discard(client)

    async def disconnect():
        active = list(clients)
        for client in active:
            client.cancel()
        await asyncio.gather(*active, return_exceptions=True)
        return len(active)

    # Synchronous Playwright owns the calling thread during the exercise.
    with asyncio.Runner() as runner, ThreadPoolExecutor(max_workers=1) as pool:
        loop = runner.get_loop()
        server = runner.run(asyncio.start_server(forward, "127.0.0.1", 0))
        job = pool.submit(loop.run_forever)

        def interrupt():
            return asyncio.run_coroutine_threadsafe(disconnect(), loop).result(5)

        try:
            yield server.sockets[0].getsockname()[1], interrupt
        finally:
            loop.call_soon_threadsafe(loop.stop)
            job.result(5)
            server.close()
            runner.run(server.wait_closed())
            runner.run(disconnect())
