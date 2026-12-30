import asyncio
import struct
from unittest.mock import AsyncMock, Mock

import pytest

from tools import gamecast, venus
from tools.gamecast_test import SWATCHES, color_stats, frame_stats


def test_remote_controls_do_not_open_an_x_display(monkeypatch):
    x11 = Mock()
    x11.XStringToKeysym.return_value = 119
    monkeypatch.setattr(venus.ct, "CDLL", lambda _: x11)
    link = Mock()
    link.is_closing.return_value = False
    link.transport.get_write_buffer_size.return_value = 0
    controls = venus.GuestControls(link)
    for event in [
        ["key", "KeyW", True],
        ["key", "KeyW", True],
        ["key", "Unknown", True],
        ["point", -1, 0],
        ["point", 1919, 1079],
        ["button", 2, True],
        ["button", 2, False],
        ["wheel", -1],
        ["move", 4096, -4096],
        ["move", 4097, 0],
        ["release"],
    ]:
        controls.event(event)
    controls.close()
    x11.XOpenDisplay.assert_not_called()
    assert not controls.held
    assert [struct.unpack("<iii", call.args[0]) for call in link.write.call_args_list] == [
        (1, 119, 1),
        (4, 1919, 1079),
        (2, 3, 1),
        (2, 3, 0),
        (2, 4, 1),
        (2, 4, 0),
        (3, 4096, -4096),
        (1, 119, 0),
        (5, 0, 0),
    ]


async def test_guest_credit_tracks_encoded_frames_and_stalls_close_the_stream():
    reader = asyncio.StreamReader()
    reader.feed_data(b"DKIF" + bytes(28))
    for seq in range(4):
        reader.feed_data(struct.pack("<IQ", 3, seq) + b"av1")
    reader.feed_eof()
    pending = set()
    ws, credits = AsyncMock(), Mock()
    credits.drain = AsyncMock()
    await gamecast.send_ivf(ws, 6, pending, reader, credits)
    assert pending == {1, 2, 3}
    assert ws.send_bytes.await_count == 3
    ws.send_bytes.assert_awaited_with(struct.pack("<BI", 1, 3) + b"av1")
    assert credits.write.call_count == 3
    credits.write.assert_called_with(b"f")
    ws.close.assert_awaited_once_with(code=1013, message=b"Playback stalled")


def test_game_frame_counter_wraps_and_counts_repeated_canvas_draws():
    assert frame_stats([254, 255, 0, 0, 2, 4], 0.1) == {
        "fresh_canvas_fps": 40.0,
        "repeated_frames": 1,
        "skipped_game_frames": 2,
    }


@pytest.mark.parametrize("ids", [[], [0], [7, 7, 7], [64, 65, 64], [0, 128]])
def test_frame_counter_rejects_missing_stale_and_inconsistent_markers(ids):
    with pytest.raises(AssertionError, match="game frame markers"):
        frame_stats(ids, 1)


def test_color_patches_detect_a_channel_error():
    assert color_stats(SWATCHES)["max_channel_error"] == 0
    shifted = [*SWATCHES[:-1], [51, 255, 202]]
    assert color_stats(shifted) == {"canvas_rgb": shifted, "max_channel_error": 15}
    with pytest.raises(ValueError):
        color_stats(shifted[:-1])
