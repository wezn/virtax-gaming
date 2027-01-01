"""The replay benchmark keeps working with the real service client and player."""

from tools.launcher import server, stream_replay


def test_replay_uses_the_normal_client_without_a_running_service(tmp_path):
    client = stream_replay.Replay(tmp_path, 1080)
    assert client.state()["phase"] == "off"
    assert client.directory == tmp_path and client.socket.parent == tmp_path
    assert client.spec.height == 1080


def test_replay_turns_on_sound_in_the_current_player():
    source = stream_replay.with_sound((server.WEB / "player.js").read_text())
    assert "if (!flying) sound." not in source and "=== 'slipstream') sound.close()" not in source
    assert "'audio'," in source and "sound.enable()" in source


def test_replay_clips_use_the_encoder_settings_of_play():
    size = 1920, 1080
    deep = stream_replay.encoding("av1-10", 120, 30, size, None)
    assert "av1_nvenc" in deep and "-highbitdepth" in deep
    assert "-highbitdepth" not in stream_replay.encoding("av1", 120, 30, size, None)
    assert "h264_nvenc" in stream_replay.encoding("h264", 120, 30, size, None)
