"""The host desktop's capture tells the encoder how many pictures to expect."""

import pytest

from tools import gamecast


@pytest.mark.parametrize("fps", [30, 60, 90, 120])
def test_fast_desktop_capture_states_its_frame_rate(monkeypatch, fps):
    monkeypatch.setenv("DISPLAY", ":1")
    args = gamecast.capture_args(fps, (1920, 1080))
    source = args[: args.index("-i")]
    assert source[source.index("-framerate") + 1] == str(fps)
    # FFmpeg guesses the lower rates correctly and there drops duplicate
    # pictures from the encoder's startup, which a fixed rate would keep.
    assert ("-r" in source) == (fps > 60)
    if fps > 60:
        assert source[source.index("-r") + 1] == str(fps)
