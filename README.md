# Virtax Gaming

Give three players the same moment in a game. Each can take a different route in a browser. When someone finds a bug, **take over their game** or replay their moves against a fix.

[Watch a 22-second playtest](docs/quick-start.mp4) · [Full demo](docs/demo.mp4) · [How it works](docs/architecture.md) · [GPU worker](https://github.com/wezn/virtax-arm64)

## Try the studio on Linux

The local demo uses Mesa software rendering. It runs without a GPU, KVM, a Virtax account or a running worker. You need [uv](https://docs.astral.sh/uv/), Make, a C compiler and [the Linux graphics packages](docs/setup.md#1-build-the-games).

<details>
<summary>Install the prerequisites on Ubuntu 24.04</summary>

```sh
sudo apt-get update
sudo apt-get install git pipx build-essential linux-libc-dev libdrm-dev libegl-dev \
  libgl-dev zlib1g-dev libegl-mesa0 libgl1-mesa-dri libgbm1 libopengl0
# Skip these two lines if uv is already on your PATH.
pipx install uv
export PATH="$HOME/.local/bin:$PATH"
```

</details>

```sh
git clone https://github.com/wezn/virtax-gaming.git
cd virtax-gaming
./ptm play
```

1. Open the **private studio link** printed in your terminal. Choose **Try as player**.
2. Move with the arrow keys or tap a neighboring tile. Collect three stars. Each tile disappears as you leave it.
3. Choose **Send run** mid-puzzle, then **Continue in studio**. You can take the next move from that exact spot.

Stop with **Ctrl+C**. Run `./ptm link` to recover the link while the studio is running. If setup fails, run `./ptm doctor --local` to check the compiler and renderer. The first launch builds the examples and installs locked Python dependencies in `.venv`.

![The Startrail source board and three independent browser players in the read-only stream view](docs/startrail.png)

**Just want to play a game?** Open [examples/beacon-bay/index.html](examples/beacon-bay/index.html) from the downloaded folder in a browser. Rotate the dials to light the lighthouses. This standalone example needs no installation and runs without the studio.

## Pick a workflow

| Goal | Start here |
| --- | --- |
| Turn a bug report into a test | Run `./ptm preview` for Neon Quay, then [replay a recorded bug](docs/guide.md#reproduce-the-recorded-bug). |
| Build a game | Run `./ptm new-game ../my-game` after the first launch. The [starter](sdk/README.md#start-a-project) includes a puzzle and a test. |
| Use an existing game | [Wrap a Linux or HTML5 game](docs/windows.md). The guide covers Pygame, LÖVE, Godot and WebGL. |
| Fork a running GPU game | [Set up the pinned ARM64 worker](docs/setup.md#2-prepare-the-real-worker) and start `./ptm run`. |
| Invite players | Follow the [playtest guide](docs/guide.md#invite-players) and [stream checklist](docs/stream.md). |
| Explore continuous streaming | Try [Slipstream](examples/slipstream/README.md) or the experimental [Windows and Vulkan lab](tools/windows/README.md). |

The local studio replays inputs in trusted native processes. On the GPU worker, Virtax snapshots a running VM with its supported graphics state. The experimental Venus Vulkan path supports live rendering only. See [recorded tests and limitations](docs/evidence/README.md).

**Keep private links out of recordings.** Studio, OBS and desktop URLs grant access. Share only a player or lobby invitation. The default server listens on loopback. [Remote viewers](docs/setup.md#4-invite-remote-viewers) use a separate HTTPS endpoint.

## Project

Originally built as *Play This Moment* for the [Virtax holiday hackathon](docs/entry.md). See [what we built](docs/guide.md#what-we-built-during-the-virtax-holiday-hackathon) and the [demo transcript](docs/transcript.md).

[Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Install a release](docs/deploy.md) · [Operations](docs/operations.md)

Virtax Gaming is licensed under [Apache-2.0](LICENSE). The fonts and the separate Virtax worker have their own terms. See [credits](docs/credits.md) and [NOTICE](NOTICE).
