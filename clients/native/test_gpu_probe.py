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
        ["--path", "all", "--finish"],
        ["--path", "direct", "--reverse"],
        ["--path", "texture", "--seconds", "0"],
        ["--path", "direct", "--wait", "901"],
    ],
)
def test_incompatible_arguments(options):
    with pytest.raises(SystemExit):
        probe.arguments(["--lock", "example", *options])


def test_one_turn_covers_every_path_in_either_order():
    def order(*extra):
        args = probe.arguments(["--lock", "example", "--path", "all", *extra])
        return [(v.path, v.decoder, v.finish) for v in probe.variants(args)]

    assert order("--reverse") == order()[::-1]
    assert len(set(order())) == 7 and order()[3] == ("direct", "cuda", False)
    assert all(decoder == "cuda" for path, decoder, _ in order() if path == "direct")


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
    assert result["color_vs_cpu"]["pixels"] == 6 and result["color_vs_cpu"]["absolute_max"] == 0
    assert result["renderer_lists_texture"] is None and result["path"] == "surface"
    assert result["frames"] == 3 and result["ms"]["interval"]["n"] == 2
    assert result["bytes_per_frame"] == {
        "converted_bytes": mode.width * mode.height * 4,
        "uploaded_bytes": 0,
        "downloaded_bytes": 0,
        "device_bytes": 0,
    }
    assert "parse_to_gl_finish" not in result["ms"]


async def test_host_checks_stay_out_of_the_measured_process():
    mode = Mode("h264", 720, 60, "balanced")
    packets = await video(mode, 90)
    args = probe.arguments(["--path", "surface", "--decoder", "cpu", "--lock", "unused"])
    job = asyncio.create_task(probe.isolated(mode, packets, probe.references(mode, packets[0]), args))
    # The safety checks start nvidia-smi from the parent every second.
    while not job.done():
        sibling = await asyncio.create_subprocess_exec("sleep", "0.05")
        await sibling.wait()
    result = await job
    assert result["frames"] == 30 and result["usage"]["processes"] == 1


async def test_cancelled_renderer_is_gone_before_cleanup_returns(monkeypatch):
    children = []
    started = asyncio.Event()
    start = asyncio.create_subprocess_exec

    async def record(*args, **kwargs):
        children.append(await start(*args, **kwargs))
        started.set()
        return children[-1]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", record)
    mode = Mode("h264", 720, 60, "balanced")
    args = probe.arguments(["--path", "surface", "--decoder", "cpu", "--lock", "unused"])
    job = asyncio.create_task(probe.isolated(mode, [b""] * 600, {}, args))
    await started.wait()
    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job
    assert children[0].returncode is not None


async def test_wrong_colors_fail_the_comparison():
    # The same picture with the other matrix, as from an FFmpeg 6 AV1 decoder.
    mode = Mode("h264", 720, 60, "balanced")
    packets = await video(mode, 62)
    reference = probe.references(mode, (await video(mode, 1, game_colors=True))[0])
    args = probe.arguments(["--path", "surface", "--decoder", "cpu", "--lock", "unused"])
    with pytest.raises(Invalid, match="Colors differ"):
        await probe.present(mode, packets, reference, args)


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
