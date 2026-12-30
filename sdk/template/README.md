# Your playable build

This directory contains the game, the OpenGL runtime and a replay test. Keep it as a standalone project. Building needs Linux, Make, a C compiler, OpenGL and zlib development headers, EGL and GBM. Software testing also needs Mesa and the Virtax Gaming CLI.

The supplied example and runtime are part of Virtax Gaming. See the included `LICENSE` and `NOTICE` files.

## Build and test

From this directory, set `PTM` to the absolute path of the launcher from the checkout or installed release.

```sh
export PTM=/absolute/path/to/ptm
make
make check
```

First, certification starts a separate copy for every button. It takes over a returned game and verifies replay. Next, a recorded test checks the expected game state and writes `build/tests.xml` for CI. The reference build ID can differ after compilation or renaming. To require matching images on the same renderer, run `"$PTM" suite tests --preview --game build --strict-pixels`.

## Play in a browser

With a development checkout, run `"$PTM" preview --game build`. Use the private studio link from your terminal. Press **S** to share, then choose **Open player**. Make a move and choose **Send run**. Open the return in the studio and download the replay test to `tests/`. Rerun `make check` after a change to see whether the move still works.

With an installed studio, run `"$PTM" stage-game build` while it is up. Open **Games** between rooms, check the build ID and switch. The studio keeps a separate copy. You can continue editing and rebuilding here. Use `"$PTM" certify build` on a prepared Virtax worker to test real GPU capture before streaming.

## Change the game

- Edit `game.c` to set the rules. `moment_start` chooses a board, `moment_action` receives a button numbered from 1, `moment_inspect` reports state and `moment_draw` renders it. Only change game state at startup and on input. A final draw uses a fraction of 1.
- Edit `board.frag` to change the picture. OpenGL 3.3 renders a 1280 × 720 framebuffer with the first row at the top. The live browser reconstructs each picture at that resolution before fitting it to the screen.
- Edit `moment.json` for the title, challenge, controls and asset list. Keep the control order and title consistent with the tests. If you add an asset, add it to the Makefile too. Build into the flat `build/` directory and keep credentials out of it.
- For a fixed-length game, set `turn_limit` to the maximum total moves from startup. Report a win or game over by that move. Remove the field for an open-ended game.
- Keep `variant-v1` only if the variant and move sequence reproduce the game. For other games, remove that field and replace the suite step with your own checks. You can still take over a return and download its inputs.

Only run trusted native code. The software preview runs it as your local user. Viewers send discrete controls and receive frames through the studio.
