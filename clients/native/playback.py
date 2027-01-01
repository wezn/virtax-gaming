"""A single ordered VM stream. Keep the decoder current and acknowledge only draws."""

import asyncio
import ctypes as ct
import json
import time
from contextlib import suppress
from dataclasses import replace

import aiohttp

from .access import CLOSED, Disconnected, Refused, SignedOut
from .controls import KEYS, Controls
from .media import DecodeError, MediaError
from .protocol import Cursor, Mode, Picture, ProtocolError, Sound, Stream


class Playback:
    def __init__(self, player, game, *, muted=False, overlay=None):
        # An overlay takes input while it is open. The game keeps running.
        self.overlay = overlay
        self.player = player
        self.game = game
        self.muted = muted
        self.controls = Controls(game.key, game.mode.height)
        self.stream = Stream(game.mode, flight=self.controls.flight)
        self.ready = asyncio.Event()
        self.sound = "mute"
        self.low_bandwidth = game.mode.quality == "economy"
        self.opus_failed = False
        self.frames = self.audio_drops = self.changes = 0
        self.cursor_hidden = False
        self.follow = self.closed = False
        self.back = True  # Ignore a button held since before play.

    async def send(self, event):
        await self.ws.send_str(json.dumps(event, separators=(",", ":")))

    async def audio_mode(self):
        if self.controls.flight:
            return
        if self.muted or self.player.audio_ms < 0:
            self.player.silence()
            self.sound = "mute"
        else:
            self.sound = "opus" if self.low_bandwidth and not self.opus_failed else "pcm"
        await self.send(["audio", self.sound])

    async def listen(self, probe):
        await self.audio_mode()
        deadline = asyncio.get_running_loop().time() + 12
        while True:
            # A peer can keep sending audio and pongs after video has stalled.
            if asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError
            async with asyncio.timeout_at(deadline):
                message = await self.ws.receive()
            received = time.perf_counter_ns()
            if message.type != aiohttp.WSMsgType.BINARY:
                if message.type == aiohttp.WSMsgType.TEXT:
                    raise ProtocolError("Expected a binary stream message")
                raise Disconnected(self.ws.close_code)
            packet = self.stream.parse(message.data, received)
            if isinstance(packet, Picture):
                # One submitted picture at a time. Apply TCP backpressure
                # instead of discarding references in an inter-frame codec.
                timing = self.player.decode(packet)
                self.player.draw(timing)
                drawn = time.perf_counter_ns()
                self.player.present(timing)
                self.frames += 1
                if probe:
                    probe.frame(self, packet, timing, received, drawn)
                await self.send(packet.ack())
                self.ready.set()
                deadline = asyncio.get_running_loop().time() + 5
                if self.frames == 1 or self.frames % self.stream.mode.fps == 0:
                    self.title(packet)
                await asyncio.sleep(0)
            elif isinstance(packet, Sound) and self.sound != "mute":
                queued = self.player.audio_ms
                try:
                    if not self.player.audio(packet):
                        self.audio_drops += 1
                    elif probe:
                        probe.audio(packet, queued)
                except MediaError:
                    if packet.opus and not self.opus_failed:
                        self.opus_failed = True
                    else:
                        self.muted = True
                    await self.audio_mode()
            elif isinstance(packet, Mode):
                self.player.configure(packet)
                self.changes += 1
                self.low_bandwidth = message.data[0] != 11 or packet.quality == "economy"
                await self.audio_mode()
            elif isinstance(packet, Cursor):
                self.cursor_hidden = packet.hidden
                if self.follow and self.controls.focused:
                    self.relative(packet.hidden)

    def title(self, picture):
        mode = self.stream.mode
        text = f"Virtax Gaming | {self.player.height}p {mode.codec} {self.player.backend} | {self.sound}"
        if self.controls.locked:
            text += " | Esc to free mouse"
        if flight := picture.flight:
            text += f" | {flight.hits.bit_count()}/24 gates | {flight.speed} km/h"
            if not flight.controls & 64:
                text += " | R to start"
        self.player.lib.vx_title(self.player.handle, text.encode())
        if self.overlay:
            self.overlay.status(self)

    def relative(self, enabled):
        self.controls.anchored = False
        if self.player.lib.vx_relative(enabled) == 0:
            self.controls.locked = enabled
        elif enabled:
            self.follow = False

    def menu(self):
        """Open the application's menu and let go of everything in the game."""
        self.follow = False
        self.relative(False)
        self.overlay.open(self)
        return self.controls.release()

    async def key(self, scan, down):
        key = KEYS.get(scan)
        if key in ("F9", "F10", "F11", "F12"):
            if down and self.controls.focused:
                if key == "F12":
                    return self.menu() if self.overlay else [["leave"]]
                if key == "F11":
                    self.player.lib.vx_fullscreen(self.player.handle)
                if key == "F10" and not self.controls.flight:
                    automatic = self.controls.automatic
                    self.follow = automatic and not self.follow
                    self.relative(
                        self.follow and self.cursor_hidden if automatic else not self.controls.locked
                    )
                    return self.controls.release()
                if key == "F9":
                    self.muted = not self.muted
                    await self.audio_mode()
            return []
        if key == "Escape" and down and self.controls.locked:
            self.follow = False
            self.relative(False)
            return self.controls.release()
        return self.controls.keyboard(scan, down)

    async def inputs(self):
        lib, handle = self.player.lib, self.player.handle
        controls = self.controls
        values = (ct.c_int * 6)()
        controls.focused = bool(lib.vx_focused(handle))
        next_poll = 0
        while True:
            output = []
            for _ in range(128):
                kind = lib.vx_poll(handle, values)
                if not kind:
                    break
                if kind == 6:
                    self.closed = True
                    return
                if kind == 10:
                    # The output was unplugged. Continue on the system's default.
                    if not self.player.sound():
                        await self.audio_mode()
                elif kind == 11:
                    self.player.lib.vx_lose(handle)
                if self.overlay and self.overlay.visible and kind not in (5, 7, 10, 11):
                    if await self.overlay.event(kind, values) == "leave":
                        return
                    continue
                if kind == 5:
                    if not values[0]:
                        self.follow = False
                        self.relative(False)
                    output += controls.focus(bool(values[0]))
                elif kind == 7:
                    output += controls.pad(None, time.monotonic())
                elif kind == 8:
                    controls.anchored = False
                elif self.ready.is_set() and controls.focused:
                    if kind == 1:
                        output += await self.key(values[0], bool(values[1]))
                    elif kind == 2:
                        output += controls.move(*values)
                    elif kind == 3:
                        output += controls.button(values[0], bool(values[1]), *values[2:])
                    elif kind == 4 and not controls.flight:
                        output.append(["wheel", values[0]])
            now = time.monotonic()
            if self.overlay and self.overlay.visible:
                if controls.focused and await self.overlay.tick(now) == "leave":
                    return
                controls.reset_pad()
            elif controls.focused and self.ready.is_set() and now >= next_poll:
                next_poll = now + 0.004
                if lib.vx_pad(handle, controls.flight, values):
                    state = (values[0] / 32767, values[1] / 32767, *(bool(x) for x in values[2:5]))
                    output += controls.pad(state, now)
                    # Other games have no pad input. Back still opens the menu.
                    back, self.back = state[4] and not self.back, state[4]
                    if back and self.overlay and not (controls.flight or controls.range):
                        output.append(["leave"])
            for event in output:
                if event[0] == "leave":
                    if not self.overlay:
                        return
                    for release in self.menu():
                        await self.send(release)
                    break
                await self.send(event)
            await asyncio.sleep(0.002 if controls.focused else 0.02)

    async def run(self, ws, *, probe=None, interactive=True):
        self.ws = ws
        tasks = [asyncio.create_task(self.listen(probe))]
        if interactive:
            tasks.append(asyncio.create_task(self.inputs()))
        if probe:
            tasks.append(asyncio.create_task(probe.exercise(self)))
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.player.silence()
            if interactive:
                self.relative(False)
            if not ws.closed:
                with suppress(aiohttp.ClientError, ConnectionError, TimeoutError):
                    async with asyncio.timeout(0.5):
                        await self.send(["release"])


async def play(
    api, game, player, *, muted=False, command=None, overlay=None, formats=(), notify=None, tries=4
):
    """Retry only a proven attachment. The server retains ownership of the VM.

    formats lists fallbacks for a picture that no decoder here can show.
    Returns the last Playback, whose closed flag means the window was closed.
    tries counts attempts in a row. Ten seconds of play start a new count.
    """
    formats = [codec for codec in formats if codec != game.mode.codec]
    if command is None:
        command = await api.prepare(game)
    previous = None
    attempt = -1
    while True:
        attempt += 1
        playback = Playback(player, game, muted=muted, overlay=overlay)
        try:
            if previous:
                await asyncio.sleep(min(3, 0.35 * 2 ** (attempt - 1)))
                command = await api.resume(game, previous)
                player.configure(game.mode)
            async with api.attach(game, command) as (ws, session):
                previous = session
                playback.controls.automatic = session.auto_mouse and not (
                    playback.controls.range or playback.controls.flight
                )
                if notify:
                    notify(None)
                started = time.monotonic()
                try:
                    await playback.run(ws)
                finally:
                    if time.monotonic() - started > 10:
                        attempt = 0
                return playback
        except Disconnected as exc:
            if exc.code in CLOSED:
                kind = SignedOut if exc.code in (1008, 4401) else Refused
                raise kind(CLOSED[exc.code]) from None
        except DecodeError:
            if player.backend != "cpu" and player.decoder == "auto":
                player.decoder = "cpu"
            elif formats:
                game = replace(game, mode=replace(game.mode, codec=formats.pop(0)))
            else:
                raise
        except (aiohttp.ClientConnectorCertificateError, aiohttp.WSServerHandshakeError):
            raise Refused("The library refused the secure connection.") from None
        except (TimeoutError, aiohttp.ClientConnectionError, ConnectionError):
            pass
        if not previous or attempt >= tries - 1:
            raise Refused("Connection lost. Check the game in the library.")
        muted = playback.muted
        if notify:
            notify("Reconnecting…")
        else:
            print("Reconnecting to the same VM…", flush=True)
