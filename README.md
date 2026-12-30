# Play This Moment

Give everyone in chat a playable copy of the moment on your stream. When someone sends a run back, **take the next move in their game**. Your original stays where you left it.

**[Watch three players take different paths (22s)](docs/quick-start.mp4)** · [Stream checklist](docs/stream.md) · [Setup](docs/setup.md) · [Bring a game](sdk/README.md)

**Continuous play experiment** · [Fly Slipstream](examples/slipstream/README.md) through 24 canyon gates on a Virtax GPU guest with held keyboard controls and a live 720p AV1 stream. [Watch the flight](docs/evidence/slipstream/flight.mp4).

**Windows on Virtax** · [Run Vector Range in a Vulkan VM](tools/windows/README.md#vector-range-inside-a-virtax-vulkan-vm) on the ARM64 GB10 and test 1080p AV1, mouse aiming and stereo audio in Chromium. This experimental path uses a disposable VM. Vulkan snapshots and forks are unavailable.

## Which way would you go?

In **Startrail**, collect three stars and reach the portal. Every tile disappears when you leave it.

![An untouched Startrail board with three stars, a locked portal and a choice of paths.](docs/evidence/discovery/board.png)

On Linux with [the build tools and Mesa installed](docs/setup.md#1-build-the-games), launch a local game.

```sh
./ptm play
```

Open the **private studio link** in your terminal. Tap a neighboring tile to move, or use the arrow keys. **Try as player** gives you [your own copy](docs/evidence/discovery/phone.png) in the same tab. **Undo** takes back a move. **Try again** restores the same board.

**Where would you hand it over?** You can finish the puzzle or choose **Send run** while there’s still a decision to make. **Continue in studio** lets you play from that exact spot.

Each launch draws a fresh board. Between rooms, **New board** changes the layout. [More about local play](docs/setup.md#practice-in-one-tab).

Live play uses the game's full 1280 × 720 monitor. The browser reuses the board during a jump and applies [lossless updates](docs/architecture.md#how-the-browser-displays-a-move) from the running game.

The first launch installs the locked runtime packages in a local environment. The preview runs native games in separate Mesa processes and reconstructs their input history. The [Virtax GPU path](#run-on-virtax) captures the running VM with its graphics state. Stop the studio with Ctrl-C or `./ptm stop`.

## Invite players

Local links work on this computer. For remote viewers, [configure an HTTPS viewer site](docs/setup.md#4-invite-remote-viewers), then open **Stream setup**. Check the site, copy the private OBS link into a Browser Source and decide whether to pin a lobby link for the stream.

![Three Startrail players exploring different routes from the same starting point.](docs/evidence/discovery/stream.png)

For a single round, choose **Share with chat** or press **S** and paste the play link in chat. Three people can play immediately after the studio verifies their copies. Others wait for a clean seat. Each viewer controls a private instance in a browser without downloading the build. One read-only OBS source shows all four monitors. Select **Show on stream** in a returned run to show chat the takeover or a side-by-side fix while keeping the player’s note private.

For a small closed playtest, choose **Start privately**. Each pass admits one person. **Room controls** lets you pause arrivals, revoke passes, reset a leaked link or remove someone from the queue. Players can reconnect with their original ticket after a link change. [Configure the audience and turn length](docs/setup.md#controlling-admission).

**Prepare a challenge before going live.** On the GPU worker, [save a named start](docs/setup.md#save-a-start-before-the-stream) before anyone joins. After a shutdown, open its private preview and restore the same playable position. During a room you can keep the shared start even if the creator has moved on.

For multiple rounds, choose **Lobby → Create lobby link**. Pin it in chat or show the lobby QR in OBS. **Keep across restarts** lets a viewer wait on the same page through an interruption. Choose **Share to lobby** to list a round once its copies are verified. A viewer can wait between rounds without occupying a game. Use `./ptm run --recover --ready-seconds 30` to give queued viewers 30 seconds to accept a seat before it passes to the next person. [How the stream lobby works](docs/setup.md#pin-one-link-for-the-stream).

## Work with returned runs

On the studio host, run `./ptm stage-game DIRECTORY` to [add a trusted build during the stream](docs/setup.md#stage-a-build-while-streaming). The studio takes a private copy so you can keep compiling. Test it or open **Games** between rooms to switch. The OBS source and lobby link stay live.

Open **Returned runs → Results** to keep reports and notes privately. For a busy stream, enable [automatic batches](docs/replay.md#automatic-batches) for the room. Each six returns are saved and checked before their playable copies are released. The last batch is saved at closing. In manual mode you can choose **Save and end**.

Between rooms, [combine batches](docs/replay.md#combine-batches) and [run the tests against a new build](docs/replay.md#run-saved-tests-in-the-studio). OBS stays on the current game. Identical cases run once. Open **Player reports** on a failed test to see who hit it and what they wrote. Download JUnit or export the cases as one ZIP for `./ptm suite`. Both downloads exclude player aliases and notes.

Choose **Save report** after testing each build. In [Test history](docs/replay.md#compare-saved-reports), compare the same cases across builds, see which fixes held up and rerun tests without losing the earlier outcomes.

Use [Find feedback](docs/replay.md#find-a-players-report) to look up a player's note across saved batches, see which cases came up most often and download one test without the private feedback.

**Pass a game from one round to the next.** Open a Startrail return, play another move if you like and select **Use as source**. The current players keep their games. End that room and share again to let chat continue from the new position. [Reusing a moment](docs/setup.md#start-the-next-playtest-from-a-return) also works with compatible saved snapshots after a studio restart.

## Reproduce the recorded bug

For a different challenge, launch `./ptm preview`. In **Neon Quay**, the developer thinks the gate is fixed. Can chat get past it? Open any returned attempt and select **Test patch** to compare the two builds.

**Download test** saves a case for later. To run the existing regression without playing, use the command below. The [recorded reproduction](docs/evidence/README.md#one-tab-practice-in-060) reveals the bug.

```sh
./ptm check docs/evidence/neon/download.json --preview
```

## Bring an existing game

**Already have a game?** A Virtax fork captures the running box, including the game’s memory. For games controlled by keys, [clicks and taps](docs/windows.md#click-or-tap-the-game), or [drags](docs/windows.md#drag-a-piece-or-aim-a-shot), [wrap the existing window](docs/windows.md) to supply the controls and monitor without adding a save system. We’ve tested Pygame, LÖVE 11.5, Godot 3.5, [Godot 4.5.1 Linux exports](docs/windows.md#bring-a-linux-export), SDL2 and GLFW 3 on the ARM64 worker. The [offline browser profile](docs/windows.md#bring-a-browser-game) also runs Canvas, WebGL 2, single-threaded Godot 4.5.1 Web exports, Phaser 3.90, Three.js r180 and a compiled WebAssembly example.

**Try [Beacon Bay](docs/windows.md#play-beacon-bay)** with `./ptm run --example beacon-bay`. Tap the dials to carry light from the star to three lighthouses. Play this standalone Canvas game in a browser or share a live turn from Virtax. [Watch four seconds of lossless 720p motion](docs/evidence/windows/beacon-bay.webp) or [inspect the measurements](docs/evidence/README.md#window-game-motion).

**Try [Bankshot](docs/windows.md#play-bankshot)** with `./ptm run --example bankshot`. Swipe to set the angle and power of your shot, tap a target or use the arrows. Your last shot carries momentum into your next one. Collect three gold rings in as few shots as possible in this Pygame example.

After [installing the window dependencies](docs/windows.md#wrap-a-game), open a folder directly on Virtax. Use `preview` in place of `run` for local play with the matching runtime installed.

```sh
./ptm setup --windows --web
./ptm run --window ../my-game
```

For repeat launches, [prepare a clean runtime](docs/windows.md#prepare-a-runtime-for-repeated-launches) once. For example, `./ptm runtime prepare web` lets the next HTML5 game start with WebKit already installed. To save a permanent build and check its controls before inviting players, use [`wrap-game` and `certify`](docs/windows.md#wrap-a-game).

Use a trusted, offline game with a fixed X11 window up to 1280 × 720. Native builds need compatible Linux ARM64 libraries. Use `--entry` to choose between multiple executables. The window draws inside the guest and VirGL presents its pixels. Godot 4 Web exports enable WebGL automatically. For other WebGL games add `--webgl`. For direct GPU rendering and access to the game’s internal score and outcome, use the [OpenGL kit](sdk/README.md).

## Start your own game

Create a standalone [Signal Cove project](sdk/README.md#start-a-project) after setup. It includes the game source, a shader, runtime, Makefile and replay test. Use a new directory.

```sh
./ptm new-game ../my-game --title "Harbor Rescue"
make -C ../my-game check PTM="$PWD/ptm"
./ptm preview --game ../my-game/build
```

Can chat light all three towers in five moves? Each switch flips its own tower and its neighbors. Share a puzzle and see what people try. [See the phone layout](docs/evidence/stream/signal-cove.png) or [check a replay after a clean rebuild](docs/evidence/README.md#signal-cove-from-a-new-project).

## Run on Virtax

[Watch the 2m 41s GPU demo (reveals the gate solution)](docs/demo.mp4) · [Read the transcript](docs/transcript.md) · [How the GPU fork works](docs/architecture.md) · [Measured runs](docs/evidence/README.md)

Use the [pinned ARM64 GPU fork](https://github.com/wezn/virtax-arm64/tree/2bc04c1145fc9ce7146a85f3152a1876c90c3cce). The [host guide](docs/setup.md#2-prepare-the-real-worker) walks through the required KVM, NVIDIA and VirGL setup. On a prepared worker, run the following in this checkout.

```sh
export VIRTAX_SRC="$(realpath ../virtax-gpu)"
./ptm setup
./ptm doctor
./ptm run
```

The app starts on loopback. Use `./ptm wall` for an OBS Browser Source and `./ptm share` for the viewer invitation. To invite remote viewers, put the separate viewer port behind your own [HTTPS origin](docs/setup.md#4-invite-remote-viewers). Keep the studio and OBS URLs private. A chat link works without a Twitch account integration.

Before sharing a game, send viewers to `/check` on that site or have them choose **Check my connection** in the lobby. The [device check](docs/operations.md#check-a-viewers-device) tests their browser and live connection without using a pass or a seat.

For a stream, `./ptm run --recover` protects the shared moment and submitted games against an interrupted studio. [Recovery instructions](docs/setup.md#protect-a-room-during-an-interruption) explain what stays on the worker and how to resume with new links. **Link options → Show QR in OBS** offers the HTTPS player link on screen for up to two minutes.

For a dedicated worker, build a release with `make package` or use `make package-offline` to include the locked Python wheels. Follow [Install and upgrade](docs/deploy.md). The installed launcher keeps a private configuration, library and recovery directory across upgrades. It includes a user service, a viewer-only Caddy configuration and a rollback command. [Operating a live playtest](docs/operations.md) covers readiness, Prometheus and recovery procedures.

Use `./ptm backup DIRECTORY` to make a verified private copy of saved games, results and test history. Add `--results-only` for a smaller copy without the VM snapshots. You can [restore one report or batch](docs/backup.md#recover-one-item) later. If the worker goes offline, [recover submissions from a stopped protected room](docs/setup.md#recover-feedback-without-the-worker) before backup. [Rehearse recovery](docs/backup.md) before relying on an archive.

**Use trusted, offline games only.** The guest can submit native GPU work to the host. Leave OBS, your editor, accounts and chat outside the guest. The default installation opens no public port. The viewer accepts fixed game controls and a note. It cannot upload a program or select a worker command.

## What makes the handback useful

A playtest needs two different moments. The first capture keeps the creator's starting point. The second captures what a viewer actually reached. The creator can continue the latter and independently rerun the former. A failed replay leaves the captured return intact.

**Neon Quay** runs a native OpenGL game with a GPU water simulation. The studio reproduces a reported bypass, loads a compatible native rule in another copy and checks all 19 power settings. The [downloaded JSON](docs/evidence/neon/download.json) can run in a new process on a compatible build. `./ptm check FILE --rule original` exits 1 on this bug. `./ptm check FILE` exits 0 when the patch passes. Startup failures, bad fixtures and replay drift exit 2.

[See the recorded gate comparison in OBS](docs/evidence/neon/on-stream.png)

**Startrail** uses the [native game kit](sdk/README.md). Its randomly generated board lives in a GL texture. It supports multi-step routes and has no application save or load code. Use **Keep run** in the GPU studio to preserve both VM snapshots privately. Open [Saved runs](docs/setup.md#saved-runs-and-upgrades) to label, verify and revisit them after a restart. Each pair takes several GiB. A downloaded move trace alone cannot reconstruct a random board.

```sh
./ptm run --game .build/startrail
# For a repeatable local board without a GPU worker
./ptm preview --game .build/startrail
```

With a compatible kit game, choose **Download replay test** for a small JSON test that includes the initial game variant and the moves before sharing. Run it in another process with a build you trust. The [regression guide](docs/replay.md) covers custom assertions, reproducibility and CI.

```sh
./ptm certify .build/startrail --preview
./ptm suite examples/startrail/tests --game .build/startrail --preview --junit .build/results.xml
```

![A returned Startrail board reopened from disk in a new studio.](docs/evidence/kit/reopened.png)

## Verify it

```sh
make setup                                # Include development tools
make lint
make test
.venv/bin/python -m playwright install chromium --only-shell
make browser                              # All three games, software path
.venv/bin/python -m tools.motion_test --hardware  # Check moving pixels on Virtax
.venv/bin/python -m tools.practice_test --hardware
./ptm prove                               # GB10 capture, fork, control and cleanup
.venv/bin/python -m tools.walkthrough      # Real browsers on the GPU worker
.venv/bin/python -m tools.kit_walkthrough --archive
.venv/bin/python -m tools.recovery_test --hardware
.venv/bin/python -m tools.capacity --hardware
.venv/bin/python -m tools.access_test --hardware
.venv/bin/python -m tools.turns_test --hardware
.venv/bin/python -m tools.operations_test --hardware
.venv/bin/python -m tools.results_test --hardware --kit
.venv/bin/python -m tools.suite_test       # 64 native Startrail cases in software
.venv/bin/python -m tools.collection_test --hardware
.venv/bin/python -m tools.collection_test --hardware --expiry
.venv/bin/python -m tools.backup_test --hardware
.venv/bin/python -m tools.relay_test --hardware
.venv/bin/python -m tools.games_test --hardware
.venv/bin/python -m tools.starter_test --hardware
.venv/bin/python -m tools.lobby_test --hardware
.venv/bin/python -m tools.load_test --hardware
.venv/bin/python -m tools.soak --hardware --stream --rounds 32
.venv/bin/python -m tools.soak --hardware --stream --rounds 64 --think-seconds 35 --out .build/hour-stream
.venv/bin/python -m tools.restart_test
.venv/bin/python -m tools.restart_test --expiry
.venv/bin/python -m tools.release_test --with-wheels --systemd --hardware
```

The [recorded browser run](docs/evidence/neon/walkthrough.json) on an NVIDIA GB10 captured tick 58 in **1,206 ms**. The three copies took another **5.80 s** to prepare and verify. Browsers joining those prewarmed seats became playable in **57–66 ms over loopback**. The fourth viewer inherited a clean start. These are single-run observations on the development host. See the [measurement protocol and hardware evidence](docs/evidence/README.md) for the exact checks and limits.

In a [66-minute GPU rehearsal](docs/evidence/README.md#stream-rehearsal) one studio served **384 scripted viewer sessions across 64 rounds** with three active seats and three viewers waiting per round. All 352 returns reached the correct batch. The same six moves produced six distinct tests, including the start and return image hashes. The read-only stream stayed connected throughout. Shutdown left no test machines, disks, networks or checkpoints.

## What we built during the Virtax holiday hackathon

- **This repository, 28–30 December 2026.** The application, room and queue service, capability gateway, browser studio, read-only stream view, original games and their artwork, game kit, private archive library, regression runner, tests and recordings.
- **Our worker extension, 26–30 December 2026.** The [separate ARM64/GPU fork](https://github.com/wezn/virtax-arm64/compare/ead3836fb93e17db9a0b2ba5b8d986d5e0d5b7b4...2bc04c1145fc9ce7146a85f3152a1876c90c3cce) provides the local worker, GPU backend, virtio-gpu display, VirGL restore and VM archives. This application uses its installed interfaces. The games use OpenGL. They do not require game-specific CUDA calls.
- **Prior and third-party work.** [Upstream Virtax](https://github.com/boxd-sh/virtax/tree/ead3836fb93e17db9a0b2ba5b8d986d5e0d5b7b4), Linux/KVM, Mesa, VirGL, NVIDIA’s driver, Ubuntu and the other dependencies retain their respective terms. See [credits](docs/credits.md).

One studio hosts one creator and one to eight active players, with discrete moves at known presentation boundaries. The defaults are three active players and twelve waiting. It does not support arbitrary desktop streaming, unmodified commercial games or a public multi-tenant service. [Scope and trade-offs](docs/scope.md) · [Entry notes](docs/entry.md)
