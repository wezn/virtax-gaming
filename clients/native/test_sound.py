"""Clock drift, late packets and bursts against a simulated output device."""

import array
import ctypes as ct
import itertools
import math

import pytest

from .media import Player
from .protocol import Mode

BLOCK = 480


@pytest.fixture
def mixer():
    with Player(Mode("h264", 720, 60, "balanced"), headless=True) as player:
        yield Mixer(player)


class Mixer:
    def __init__(self, player):
        self.player = player
        self.out = (ct.c_int16 * (496 * 2))()
        self.lead = ct.c_int()

    def block(self, pcm, queued, now):
        count = self.player.lib.vx_mix(
            self.player.handle, pcm, queued, int(now), self.out, ct.byref(self.lead)
        )
        return count, self.lead.value


def tone(start, hz=1000, gain=8000):
    block = array.array("h")
    for i in range(start, start + BLOCK):
        block.extend([round(gain * math.sin(2 * math.pi * hz * i / 48000))] * 2)
    return block.tobytes()


def simulate(mixer, ppm, minutes, *, jitter=lambda i: 0):
    """Packets arrive every 10 ms of host time. The device plays on its own clock."""
    queue, dry, levels = 0.0, 0, []
    rate, last = 48 * (1 + ppm / 1e6), 0.0
    sample = tone(0)
    for i in range(round(minutes * 6000)):
        now = max(last, i * 10 + jitter(i))
        # The device takes whole blocks of 256 samples.
        queue -= (now - last) * rate
        last = now
        if queue < 0:
            dry += i > 0
            queue = 0
        count, lead = mixer.block(sample, int(queue) // 256 * 256 if queue >= 256 else int(queue > 0), now)
        queue += count + lead
        levels.append(queue / 48)
    return dry, levels


@pytest.mark.parametrize("ppm", [-300, -50, 0, 50, 300])
def test_an_hour_of_clock_drift_neither_grows_nor_drains_the_queue(mixer, ppm):
    dry, levels = simulate(mixer, ppm, 60)
    # Uncorrected, 300 ppm adds or removes 1080 ms in an hour.
    assert dry == 0
    steady = levels[1000:]
    assert 14 < min(steady) and max(steady) < 38


def test_burst_after_a_pause_drains_without_a_gap(mixer):
    queue = 60 * 48
    for i in range(1500):
        count, lead = mixer.block(tone(i * BLOCK), queue, i * 10)
        assert i == 0 or not lead
        assert 474 <= count <= 486
        queue += count - BLOCK
    assert queue / 48 < 25


def test_late_sound_earns_a_longer_cushion_but_silence_does_not(mixer):
    quiet = bytes(1920)
    assert mixer.block(tone(0), 0, 0)[1] == 15 * 48
    assert mixer.block(tone(480), 0, 100)[1] == 15 * 48  # The first late packet.
    assert mixer.block(tone(960), 0, 200)[1] == 24 * 48  # Another within 300 ms.
    mixer.block(quiet, 900, 210)
    mixer.player.silence()
    mixer.block(quiet, 0, 0)
    for i in range(1, 5):
        assert mixer.block(quiet, 0, i * 100)[1] == 15 * 48


def test_samples_pass_through_unchanged_and_correction_keeps_the_tone(mixer):
    source = tone(0) + tone(480)
    mixer.block(source[:1920], 0, 0)
    count, _ = mixer.block(source[1920:], 15 * 48, 10)
    # Seven samples of fixed filter delay. Every value is bit exact.
    wide = array.array("h", source)
    assert count == BLOCK
    assert mixer.out[:960] == wide[960 - 16 : 1920 - 16].tolist()
    # Under full correction the waveform still has no step larger than the tone's own.
    joined = []
    for i in range(2, 60):
        count, _ = mixer.block(tone(i * BLOCK), 60 * 48, i * 10)
        joined += mixer.out[: count * 2 : 2]
    steepest = 8000 * 2 * math.pi * 1000 / 48000 * 1.02
    assert max(abs(b - a) for a, b in itertools.pairwise(joined)) < steepest + 2


def test_volume_scales_without_touching_the_packet(mixer):
    source = tone(0, gain=20000)
    mixer.player.lib.vx_volume(mixer.player.handle, 50)
    mixer.block(source, 0, 0)
    assert 9900 < max(mixer.out[:960]) <= 10000
    mixer.player.lib.vx_volume(mixer.player.handle, 0)
    mixer.block(source, 900, 10)
    assert not any(mixer.out[:900])
