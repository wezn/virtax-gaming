"""Scripted input for trying an operator's own game."""

import argparse

import pytest

from tools.launcher import compat, title


def test_steps_are_ordered_and_checked():
    assert title.steps("9:shot,3:Enter,5:KeyW*2,8:click") == [
        (3, "Enter", 0.1),
        (5, "KeyW", 2),
        (8, "click", 0.1),
        (9, "shot", 0.1),
    ]
    assert title.steps("") == []
    with pytest.raises(argparse.ArgumentTypeError, match="rm"):
        title.steps("1:rm")
    with pytest.raises(ValueError):
        title.steps("soon:Enter")


def test_flat_screen_is_not_a_picture():
    flat = bytes([16]) * compat.FRAME
    assert len(set(title.grid(flat))) == 1
    varied = bytes(i // compat.WIDTH * 200 // compat.HEIGHT for i in range(compat.WIDTH * compat.HEIGHT))
    assert len(set(title.grid(varied))) >= 12


class Speaker:
    def __init__(self, heard):
        self.heard, self.level = heard, 0

    @property
    def peak(self):
        return self.level

    @peak.setter
    def peak(self, value):
        self.level = value


class Keys:
    """Every press makes a sound, unless the guest's audio is asleep."""

    def __init__(self, speaker):
        self.speaker = speaker
        self.writer = self

    def switch(self, kind, code, down):
        if self.speaker.heard:
            self.speaker.level = 9000

    async def drain(self):
        pass


async def test_every_hit_after_silence_must_be_heard(monkeypatch):
    speaker = Speaker(True)
    delays = await compat.hits(Keys(speaker), speaker, count=2)
    assert len(delays) == 2 and max(delays) < 200
    silent = Speaker(False)
    clock = iter(range(1000))
    monkeypatch.setattr(compat.time, "monotonic", lambda: next(clock))
    with pytest.raises(compat.Stopped, match="made no sound"):
        await compat.hits(Keys(silent), silent)
