"""Exercise the optional probe with synthetic video and no graphics device."""

import asyncio

import pytest

from . import gpu_probe as probe
from . import media, trial
from .benchmark import Invalid
from .fixtures import video
from .protocol import Mode


@pytest.mark.parametrize(
    "options",
    [
        [],
        ["--path", "direct", "--decoder", "cpu"],
        ["--path", "surface", "--vsync"],
        ["--path", "surface", "--finish"],
        ["--path", "texture", "--seconds", "0"],
        ["--path", "direct", "--wait", "901"],
    ],
)
def test_incompatible_arguments(options):
    with pytest.raises(SystemExit):
        probe.arguments(["--lock", "example", *options])


def test_expected_markers():
    probe.verify(0, 0)
    probe.verify(200, 1)
    for marker, frame in [(190, 1), (60, 0), (-1, 0), (255, 0), (0, 1)]:
        with pytest.raises(Invalid):
            probe.verify(marker, frame)


@pytest.mark.parametrize("headless,decoder", [(True, "cuda"), (False, "cpu"), (False, "vaapi")])
def test_direct_requires_compatible_decoder_and_window(headless, decoder, monkeypatch):
    monkeypatch.setattr(media, "library", lambda *_: pytest.fail("Opened an invalid combination"))
    with pytest.raises(media.MediaError, match="CUDA"):
        media.Player(Mode("av1", 720, 60, "balanced"), headless=headless, decoder=decoder, direct=True)


def test_separate_libraries_and_abi(monkeypatch):
    names = []

    def unavailable(path):
        names.append(path.rsplit("/", 1)[-1])
        raise OSError

    monkeypatch.setattr(media.ct, "CDLL", unavailable)
    for direct in (False, True):
        with pytest.raises(media.MediaError, match="cuda-gl" if direct else "desktop client"):
            media.library(direct)
    assert names == ["media.so", "cuda-gl.so"]


async def test_cpu_probe_uses_only_synthetic_pixels():
    mode = Mode("h264", 720, 60, "balanced")
    packets = await video(mode, 63)
    args = probe.arguments(["--path", "surface", "--decoder", "cpu", "--lock", "unused"])
    reference = probe.references(mode, packets[0])
    result = await probe.present(mode, packets, reference, args)
    assert result["backend"] == "cpu" and result["renderer"] == "surface"
    assert result["color_vs_cpu"]["pixels"] == 18 and result["color_vs_cpu"]["absolute_max"] == 0
    assert result["renderer_lists_texture"] is None and result["path"] == "surface"
    assert result["frames"] == 3 and result["ms"]["interval"]["n"] == 2
    assert result["bytes_per_frame"] == {
        "converted_bytes": mode.width * mode.height * 4,
        "uploaded_bytes": 0,
        "downloaded_bytes": 0,
        "device_bytes": 0,
    }
    assert "parse_to_gl_finish" not in result["ms"]


async def test_stop_synthetic_renderer_if_a_game_starts(tmp_path, monkeypatch):
    monkeypatch.setattr(trial.vm_demo, "RUNTIME", tmp_path)
    monkeypatch.setattr(trial.vm_demo, "PLAY", tmp_path)
    closed = asyncio.Event()

    async def renderer():
        try:
            await asyncio.Event().wait()
        finally:
            closed.set()

    async def admit_game(tasks, **_):
        await asyncio.sleep(0)
        (tmp_path / "virtax-range-demo-other").mkdir()
        return set(), tasks

    monkeypatch.setattr(asyncio, "wait", admit_game)
    with pytest.raises(trial.host.Refused, match="another game"):
        await trial.supervise(None, renderer)
    assert closed.is_set()
    assert (tmp_path / "virtax-range-demo-other").is_dir()


@pytest.mark.parametrize("codec", ["av1", "h264"])
async def test_synthetic_game_color_tags_match_the_server(codec):
    from .vm_colors import PICKS, reference

    mode = Mode(codec, 720, 60, "balanced")
    packets = await video(mode, PICKS[-1], game_colors=True)
    tags, _ = reference(mode, [packet[5:] for packet in packets])
    assert tags == {"matrix": "smpte170m", "bt709_primaries": True, "srgb_transfer": True}
