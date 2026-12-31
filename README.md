# Virtax Gaming

**Cloud gaming and live playtests on your own hardware.** Stream a game to your browser. When you want feedback, share a playable snapshot with chat and take over a viewer’s run while you’re still live.

[Watch Overwatch gameplay (26s)](docs/evidence/windows/overwatch.mp4) · [Watch a playtest (22s)](docs/quick-start.mp4) · [Try the studio without a GPU](#try-the-studio-on-linux) · [GPU setup](docs/setup.md#2-prepare-the-real-worker)

## Play remotely with Gamecast

[Try VM games](examples/launcher/VM-GAMES.md) with `./ptm vm-games` on a prepared ARM64 GPU host. Aim at a target in a Windows game, switch to a Linux flight through a canyon and return to your score. Each game runs in its own Virtax virtual machine. See the [startup and input measurements](examples/launcher/MEASUREMENTS.md).

[Set up your personal game library](examples/launcher/README.md) to keep the VM games alongside your desktop launchers and reconnect from one private bookmark.

We played **Overwatch** in a browser. Gamecast streamed **1440p AV1 video** from an NVIDIA GB10 and sent our keyboard and mouse input back to the game.

[![Watch 26 seconds of Overwatch in Gamecast. Brigitte raises her shield in the Practice Range. The browser player shows a 1440p AV1 stream.](docs/evidence/windows/overwatch.webp)](docs/evidence/windows/overwatch.mp4)

In this [Practice Range session](tools/windows/README.md#overwatch-gameplay-on-the-gb10), Overwatch ran directly on the host. To try streaming from a Virtax VM, [fly through a canyon in Slipstream](examples/slipstream/README.md) or [practice your aim in Vector Range](tools/windows/README.md#vector-range-inside-a-virtax-vulkan-vm). [Watch the flight (12s)](docs/evidence/slipstream/flight.mp4)

## Give chat a playable snapshot

“Can anyone get through this gate?” Press **S** in the studio to capture a [supported offline game](docs/scope.md#which-games-fit), then post one play link in chat. Each viewer gets an independent copy at that exact spot in their browser, with no game download. By default, three can play at once and twelve more can wait in the queue.

Watch their attempts side by side in OBS. When someone gets through, they can choose **Send run** and add a private note. You can take over on the far side of the gate, then [replay their move against a fix](docs/guide.md#reproduce-the-recorded-bug). Your original game stays untouched.

In the [Neon Quay demo](docs/demo.mp4), the studio took **7 seconds** to capture the game and prepare three playable copies. Opening a returned snapshot took **2.1 seconds**. We [measured both](docs/evidence/neon/walkthrough.json) on a single GB10, excluding internet latency.

![Startrail in the stream view. The original board is at top left while Nova, Pip and Echo explore three different routes.](docs/startrail.png)

## Try the studio on Linux

Try both sides of a playtest in one tab. **No GPU, KVM, Virtax account or worker required.** The local demo uses Mesa software rendering and replays your moves to restore a position.

You’ll need Python 3.12 or 3.13, [uv](https://docs.astral.sh/uv/), Make, a C11 compiler and [the Linux graphics packages](docs/setup.md#1-build-the-games).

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

The first launch downloads the locked Python dependencies into `.venv` and builds the games. Keep the terminal open.

1. Open the **private studio link** in your terminal and choose **Try as player**.
2. In **Startrail**, press the right arrow key or tap the tile to the astronaut’s right. The tile you left disappears.
3. Choose **Send run**, add an optional note and confirm.
4. Select **Continue in studio** to make the next move from the same tile. Can you collect all three stars and reach the portal?

Stop with **Ctrl+C**. Use `./ptm link` in a second terminal to recover the link. If the studio won’t start, run `./ptm doctor --local` or see [troubleshooting](docs/setup.md#if-the-studio-does-not-start).

**Just want to play a game?** Open [examples/beacon-bay/index.html](examples/beacon-bay/index.html) from the downloaded folder in a browser. Rotate the dials to light the lighthouses. This standalone example needs no installation and runs without the studio.

## Run your own playtest

On the [Virtax GPU worker](https://github.com/wezn/virtax-arm64), the studio snapshots a running VM, including its supported OpenGL state. One snapshot preserves the shared start. A second captures the viewer’s game so you can continue it even after they leave. The experimental Vulkan stream supports live play only.

[How snapshots work](docs/architecture.md) · [Recorded tests and limits](docs/evidence/README.md)

| Goal | Start here |
| --- | --- |
| Share a snapshot | [Set up the ARM64 worker](docs/setup.md#2-prepare-the-real-worker) and start `./ptm run`. |
| Invite viewers | Configure the [HTTPS viewer site](docs/setup.md#4-invite-remote-viewers), then [share a play link](docs/guide.md#invite-players). |
| Show the playtest in OBS | Follow the [stream checklist](docs/stream.md) to show the game grid or a returned run. |
| Use an existing game | [Wrap a Linux or HTML5 game](docs/windows.md). The guide covers Pygame, LÖVE, Godot and WebGL. |
| Build a game | Run `./ptm new-game ../my-game`. The [starter](sdk/README.md#start-a-project) includes a puzzle and a replay test. |
| Turn feedback into a test | Try `./ptm preview` for Neon Quay, then [run saved tests against another build](docs/replay.md#run-saved-tests-in-the-studio). |

**Share only player or lobby invitations.** Keep studio, OBS and Gamecast desktop links private and out of recordings. The server listens on loopback by default. Run only [trusted games](SECURITY.md#run-a-private-playtest).

## Project

Originally built as *Play This Moment* for the [Virtax holiday hackathon](docs/entry.md). See [what we built](docs/guide.md#what-we-built-during-the-virtax-holiday-hackathon) and the [demo transcript](docs/transcript.md).

[Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Install a release](docs/deploy.md) · [Operations](docs/operations.md)

The original Virtax Gaming code and examples are licensed under [Apache-2.0](LICENSE). See [credits](docs/credits.md) for the Overwatch footage, fonts and separate Virtax worker, and [NOTICE](NOTICE) for attribution.
