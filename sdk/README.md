# Bring a game

This kit targets a **trusted, offline, turn-based OpenGL game**. It gives a developer a small porting surface for live playtests. The game handles inputs and drawing. The worker saves and forks the entire running guest. No game-specific serializer runs during capture or restore.

## Start a project

After [installing the build dependencies](../docs/setup.md#1-build-the-games), choose a new directory. From a development checkout run the following commands.

```sh
./ptm new-game ../my-game --title "Harbor Rescue"
make -C ../my-game check PTM="$PWD/ptm"
./ptm preview --game ../my-game/build
```

The same generator is available in an installed release. Use the installed `ptm` path in `make check`. To play on an installed studio, run `ptm stage-game ../my-game/build` and select the new build under **Games**. The generator prints commands for your installation. It needs no network, worker or existing studio. It refuses to overwrite a project.

The default example, [Signal Cove](../examples/signal-cove/game.c), has three switches and five moves. Each switch toggles its beacon and the adjacent beacons. In the software preview press **S** at the start. Choose **Open player**, press **Left** and **Center** and send the run. Open the return and press **Right**. On hardware there are four possible initial puzzles. All are solvable in two or three moves.

Edit `game.c`, `board.frag` and `moment.json` in your project. Run `make check` again after changes. It tests the declared controls, capture, handback and replay, then runs the included regression fixture and writes `build/tests.xml`. Save a viewer's **Download replay test** in `tests/` to add a case. The fixture records the original build hash. Its title is adapted to the project name so a renamed build can replay the same case. Changes to the build ID alone do not fail a test.

To start with a game that keeps its board in GPU memory, choose `./ptm new-game ../my-trail --example startrail`. The [Startrail](../examples/startrail/game.c) board lives in a 7 × 5 RGBA8UI texture. The astronaut leaves a disappearing trail. Each hardware boot chooses a layout. Pressing a direction reads the destination tile from OpenGL. A new game with the same move list can have a different layout.

## Run the example

```sh
make setup
./ptm preview --game .build/startrail
# On a configured GPU worker, after stopping the preview
./ptm run --game .build/startrail
```

In the studio, press Right once and share. In a player tab press Up, Right, Down, Right. Send that run. Open the return in the studio and press Right again. Select **Replay moves** to check all four recorded inputs from a fresh copy of the shared board. Replay and takeover each have their own private machine.

The preview uses a fixed board. From the very beginning, one winning route is Right, Down, Right, Up, Right, Right, Down, Right, Right, Up. In a hardware VM, use the lit stars to choose the two detours.

## Wire in a game

The executable implements four functions from [moment.h](moment.h). [runner.c](runner.c) owns the request loop, OpenGL context, framebuffer and screen presentation. A game can keep whatever in-memory objects it needs between moves.

| Hook | What the game does |
| --- | --- |
| `moment_start(uint32_t variant)` | Initialize once. A hardware process receives fresh entropy. The software preview uses a constant variant so it can reconstruct inputs. |
| `moment_action(unsigned button)` | Apply one logical move. The first declared button is 1. Complete simulation changes before returning. An invalid game move can leave the position alone. It still consumes a turn. |
| `moment_draw(float fraction)` | Render into the currently bound 1280 × 720 framebuffer. Use the fraction to show motion. The final draw is 1.0. Leave simulation state unchanged. |
| `moment_inspect(void)` | Return a `MomentState` with an observation fingerprint, integer score and phase. Use `MOMENT_PLAYING`, `MOMENT_WON` or `MOMENT_OVER`. Inspections can occur after any input. |

A fingerprint helps verify state. Restoring it requires the underlying game data. For Startrail, the function reads and hashes 140 bytes of texture data, erases the temporary buffer and incorporates the position. The exact framebuffer and process checks are independent of that fingerprint.

Supply OpenGL 3.3 core rendering code. Use the GL context created by the runtime. Render with the first readback row at the top. Each browser frame samples every other pixel in both directions. Use doubled texels for sharp 640 × 360 art. The full-resolution monitor bytes are still checked. The game runs without an X server or Wayland compositor. Stop work between moves, finish writes before the final frame and leave the OpenGL pixel pack state at its defaults.

### Build layout

Start with [the example manifest](../examples/startrail/moment.json). The studio reads it on the operator’s machine. There is no HTTP upload endpoint.

```json
{
  "format": "moment.game/v1",
  "title": "Startrail",
  "challenge": "Collect all three stars and reach the portal. Every tile you leave disappears.",
  "controls": ["Left", "Up", "Right", "Down"],
  "replay": "variant-v1",
  "assets": ["board.frag"]
}
```

Make a flat directory with `moment.json`, an executable named `game` and the files listed in `assets`. Declare one to six unique buttons with short names. Keys 1–6 match the manifest order. Controls named Left, Up, Right or Down also receive arrow keys. The loader accepts up to 96 ordinary asset files and 96 MiB in total. It rejects links, subdirectories, duplicate names and reserved protocol filenames. See [the loader](../serve/bundle.py) for exact limits.

For a game with a fixed move budget, set `"turn_limit": 5` in the manifest. The count includes moves made before sharing. The viewer sees the smaller of the remaining game budget and the studio limit. Return `MOMENT_WON` or `MOMENT_OVER` on or before that final move. If a game still returns `MOMENT_PLAYING` at its declared limit the studio rejects that reply. Omit the field for games without a fixed limit.

Build on the same architecture as the target. This compiles the supplied example from scratch into a different directory.

```sh
mkdir -p .build/my-game
cc -O2 -std=gnu11 -Igame -Isdk sdk/runner.c game/platform.c examples/startrail/game.c \
  -l:libEGL.so.1 -l:libOpenGL.so.0 -l:libgbm.so.1 -lz -ldl -o .build/my-game/game
cp examples/startrail/board.frag examples/startrail/moment.json .build/my-game/
./ptm preview --game .build/my-game
```

Replace the game source, shader and manifest with your own. Link additional libraries statically or supply compatible runtime dependencies with the build. The GPU guest is Ubuntu 24.04 ARM64 with Mesa staged offline. Game files run from the same working directory. Do not put credentials in that directory. Never point the software preview at untrusted native code.

### Validate your build

Run `./ptm certify .build/my-game --preview` first. Omit `--preview` on a prepared worker. The command probes every declared control from an independent copy, checks that the original stays unchanged, takes over a returned game and verifies the replay. You can select a specific challenge with `--setup 3 --moves 2,3,4,3`. A successful check covers that route and those controls on the selected backend.

The optional `"replay": "variant-v1"` field tells the studio that the unsigned 32-bit value passed to `moment_start` and the player inputs determine the game’s observable state. Use the current SDK runner and a deterministic random number generator initialized from that value. Leave the field out for games that rely on external state, time or extra randomness. With the field present, certification also starts a fresh process with that variant and checks the two original monitor hashes.

For a stream with several approved builds, supply one `--also-game DIRECTORY` per additional game. Use [`./ptm stage-game DIRECTORY`](../docs/setup.md#stage-a-build-while-streaming) to add a verified copy of a new build to a running studio. [Switch between rounds](../docs/setup.md#switch-games-between-rounds) from the studio using the build ID, even when two builds have the same title.

## Capture, return and replay

- During setup the source can use up to 12 moves. Share at any active turn.
- **Use as source** can make an active takeover through move 12 the starting position for another room. The whole route up to that point becomes the next replay's setup. See [starting another playtest from a return](../docs/setup.md#start-the-next-playtest-from-a-return).
- Players have up to 16 moves on one route, 32 total across retries. Retry restores the shared point. Returning a run ends the player's turn. The creator can continue an active return for up to 12 more moves.
- A replay checks the turn of each input and compares the final score, phase, fingerprint and monitor image. If a game reads time, fresh randomness or external state after capture, replay can diverge. The returned checkpoint remains available for takeover.
- **Download inputs** writes a `moment.inputs/v1` trace containing the build hash, starting observation, ordered buttons with turns, returned observation and display hashes. It contains no VM memory. A trace alone cannot recreate an arbitrary random board.
- **Download replay test** adds the variant, setup moves, title, controls and expected result for compatible games. [Replay it against a fresh build](../docs/replay.md) and write JUnit results.
- **Keep run** on a GPU studio preserves both underlying snapshots. Use `./ptm saved` and `./ptm review ID` to replay after shutdown. [Neon Quay’s test driver](../serve/cases.py) demonstrates a game-specific assertion and a compatible patch.
- The sample’s three draws per move and the move limits bound the demonstration’s graphics traffic. A custom game can exceed the renderer’s checkpoint budget sooner. Test the longest permitted path and a capture of an already restored copy.

Run `.venv/bin/python -m tools.kit_walkthrough --archive` after installing the Playwright browser for a complete hardware exercise with an isolated save, restart, verified replay and deletion of that test save.
