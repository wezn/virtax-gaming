# Bring a Linux game window

A Virtax snapshot preserves the running machine, including the game process, memory, disk and display. A game still needs to start in that machine. The studio also needs a way to send input, stop at a playable moment and get a picture. For many keyboard, point-and-click and drag games the window adapter can do this without source changes or a custom save format.

Use a **trusted, offline, single-window game** that you have permission to run and share. The worker runs Linux ARM64. A native build must match its CPU and installed libraries. The adapter starts a private X11 display and looks for a visible, fixed-size window from 32 × 32 through 1280 × 720. Smaller windows keep their aspect ratio. A game that exits on a win, changes windows, depends on another server, or needs continuous mouse or analog input is a poor fit.

## Wrap a game

Follow [setup](setup.md) and add the Ubuntu packages `libx11-dev` and `libxtst6` on the machine building the adapter. On the worker, run `./ptm setup --windows` for Linux games, `./ptm setup --web` for HTML5, or `./ptm setup --windows --web` for both. Each guest receives just its selected package layer.

In a source checkout, open a game folder with one command. The default controls are the four arrows. Use `--tap` for clicks or `--drag` for swipes and taps.

```sh
./ptm run --window ../my-game
```

For example, use `./ptm run --window ../puzzle/dist --drag --control Undo=u` for an HTML5 puzzle. To try it locally, use `./ptm preview --window ../puzzle/dist --drag --control Undo=u` with the host runtime installed. Preview runs the game under your user account.

The studio makes a private temporary build from the folder at startup and removes it on normal shutdown. Editing your project leaves that build unchanged. A protected room requires the same build to resume. For a lasting copy, use `wrap-game` and `--game` as shown below. Both paths accept the same window settings.

| Profile | Entry in the game folder | Guest runtime |
| --- | --- | --- |
| `pygame` | `main.py` or `--entry path/to/game.py` | System Python 3 and Pygame |
| `love` | `main.lua` at the root, a single `.love` archive or `--entry build/game.love` | LÖVE 11.5 |
| `godot3` | `project.godot` at the root | Godot 3.5 runner with GLES2 |
| `godot4` | Linux ARM64 export and matching `.pck` | Bundled engine, X11 and OpenGL Compatibility |
| `web` | `index.html`, a single HTML page or `--entry path/to/game.html` | WebKitGTK 4.1 with Canvas 2D or opt-in WebGL |
| `godot4-web` | Godot 4 single-threaded Web export | WebKitGTK with WebGL and 1 GiB guest memory |
| `native` | One executable or `--entry my-game` | SDL2, SDL2_image, SDL2_ttf, SDL2_mixer and GLFW 3 |

For a packaged LÖVE game, run `./ptm run --window "../Downloads/Board Game.love"`. Only the selected archive is bundled. The same file works with `preview --window` and `wrap-game`. The archive should contain `main.lua` at its root. When opening a folder instead, `main.lua` takes priority over an archive. Choose a specific release with `--entry` if the folder contains several.

The builder infers the profile from the entry. Specify `--runtime` to disambiguate. Supply a clean folder containing only the game and its assets. Keep the entire bundle under 96 MiB. Nested asset paths are preserved. Links, special files and hidden files are refused. Version-control directories and Python bytecode caches are skipped. Keep credentials out of the folder. There is no shell command field or viewer upload.

```sh
./ptm wrap-game ../my-game ../my-build --title "My Game"
./ptm certify ../my-build --require-change --screens ../my-check
./ptm run --game ../my-build
```

Choose a new output folder for each build and a fresh directory for `--screens`. That flag writes full 1280 × 720 PNGs of the start, each independent input, the player’s moves, the return and the first move after takeover. Open `start.png` and `move-01.png` to catch a loading screen or a misdirected input. The report maps each file to the hash of the monitor pixels.

`--require-change` exits with code 1 if every probe and player move leaves the same settled picture. This catches a frozen screen even when the machine restores and replays it perfectly. A route that moves and returns to its start still counts. Animation alone can also change pixels, so check the images against the intended response. Without the flag a static window produces a warning.

By default the four buttons send Left, Up, Right and Down. To use your own, supply one to six distinct `--control LABEL=KEY` arguments. For example, `--control Left=a --control Right=d --control Jump=space`. Keys can be the four arrows, a lowercase letter, a digit, `space`, `Return`, `Tab`, `Escape`, `BackSpace`, `Shift_L` or `Control_L`.

The browser shows the usable shortcut on each button. Arrow keys, letters, Space and Enter can control the game directly. A mapped letter takes priority over the studio shortcut while the buttons are visible. The number row always selects buttons 1–6 in order. Use the buttons or their numbers for guest navigation keys and modifiers so Tab and Escape keep working in the browser. Press `?` to check the layout.

## Prepare a runtime for repeated launches

The first launch of a window game installs packages in an empty guest. If you regularly switch builds, you can do that work once. On a prepared Virtax worker, choose a profile from the table above.

```sh
./ptm runtime prepare web
./ptm runtime list
./ptm run --window ../puzzle/dist --tap
```

Preparation starts a new offline box and installs the verified Mesa and window packages. It saves a private Virtax archive **before any game files are sent** and releases the guest and checkpoint. There is no idle VM. Each launch imports a fresh copy, checks that the game folder is empty and uploads your current build. You can still change games, controls and artwork between launches. Player seats always fork from the creator’s current game.

This also works with `--example`, `--game` and hardware `certify` in the same state directory. Choose `pygame` for Bankshot and `web` for Beacon Bay. Linux Godot 4 exports use the same prepared runtime as `native`. Godot 4 Web has a separate `godot4-web` profile because it needs more guest memory. Local software preview never uses these archives.

Allow up to 3 GiB of persistent space per prepared profile, plus room for the temporary VM and capture. Archives contain guest memory and disks. Keep the studio state directory private. Prepared runtimes are rebuildable and excluded from studio backups.

The worker checks the archive checksum before import. If the archive is missing, outdated, damaged or rejected by the worker, the studio installs the packages in a fresh guest. Matching covers the worker path and binaries, kernel, image reference, package archives and guest configuration. A prepared runtime keeps the resolved image digest shown by `runtime list` even if a registry tag later moves. Run `runtime prepare` again to refresh it. To release the space, use `./ptm runtime remove web`. Existing rooms and saved games keep their own copies.

## Bring a Linux export

For a Linux ARM64 build, keep the executable bit set on the game. The builder can pick a single top-level ELF executable. If the folder also includes another executable, use `--entry "My Game.arm64"` to choose one. The worker checks the CPU type while wrapping. Windows executables need a Linux or web export.

For **Godot 4**, export a Linux ARM64 release using the Compatibility renderer. Copy the executable and its matching pack into the same clean directory. For example, `My Game.arm64` and `My Game.pck`. The builder checks the pack header and launches the included engine with X11, a window and dummy audio. For a pack embedded in the executable, specify `--runtime godot4`. An unexported `project.godot` uses the Godot 3 runner and a version 4 project will produce a hint to export first.

```sh
./ptm wrap-game ../exports/linux ../game-build --title "My Game"
./ptm certify ../game-build
```

## Click or tap the game

Use `--tap` for games where you pick a card, select a unit or click a tile. A mouse click or phone tap sends one left-button press and release to the private game window. The game sees the same position on desktop, mobile and in fullscreen. The black bars around the picture are inactive. Each click counts as one move. Choose the drag option below if the game needs the pointer to move while pressed.

```sh
./ptm wrap-game ../my-game ../click-build --tap
./ptm certify ../click-build --moves 120x80,240x160
./ptm run --game ../click-build
```

With `--tap` alone there are no keyboard buttons. Add `--control Undo=u --control Restart=r` to offer both kinds of input. You can also Tab to the game, aim with the arrow keys and press Enter to click. Hold Shift with an arrow to move by one pixel.

For a scripted test, `120x80` means 120 pixels from the left and 80 pixels from the top of the **game window**, starting at zero. Window size appears in the certification report. You can mix taps and button numbers in `--setup` and `--moves`. The independent tap check uses the first player tap you specify, or the center by default. A handoff keeps the coordinates in its input trace so the studio can replay them on the original snapshot.

## Drag a piece or aim a shot

Use `--drag` to enable both taps and straight drags. Press or touch the game and move to aim. The line previews the gesture locally. Release inside the game to send **one move**. Releasing outside, pressing Escape or cancelling the touch costs no move. Small slips under five CSS pixels count as taps. For keyboard access, Tab to the screen, aim with arrows and press Space to mark the start. Use arrows again and press Enter to drop.

```sh
./ptm wrap-game tools/window_fixtures/taps ../drag-build --drag --control Left=a --press-ms 110 --step-ms 380
./ptm certify ../drag-build --moves 240x180-384x216,384x216-70x120,1,200x40 --require-change --screens ../drag-check
```

Each drag records both endpoints in the original game window. The guest presses the left button, moves along a straight line in eight steps over `--press-ms` and releases at the exact destination. Use a long enough move for the game to respond after the release. The independent probe uses your first drag, or a horizontal drag across the center. Handbacks and replay preserve the endpoints. Freehand paths, continuous motion, hover and multi-touch are outside this mode.

## Bring a browser game

Use the static output directory from your build. The launcher picks `index.html` or a single top-level HTML page. For a nested game or multiple pages, choose one with `--entry "play/My Game.html"`. Relative URLs resolve from that page. Keep the JavaScript, fonts and assets local. The game runs in a 1280 × 720 WebKitGTK window inside the guest. The viewer receives the virtual monitor and sends button presses. Game scripts stay in the box.

The launcher uses an ephemeral profile and a private `ptm://game/` origin for the build. It supports inline scripts, ES modules, relative asset requests and WebAssembly. There is no development server. Use keyboard, click or pointer events. The profile disables media capture, mutes the window and blocks navigation outside the game. Remote scripts, logins, server APIs, controller input and browser storage shared with the player are outside this profile.

```sh
./ptm setup --web
./ptm wrap-game ../my-game/dist ../web-build --title "My Game"
./ptm certify ../web-build
./ptm run --game ../web-build
```

On Ubuntu, optional local preview also needs `python3-gi` and `gir1.2-webkit2-4.1` for the system Python. The [Canvas example](../tools/window_fixtures/web/index.html) loads a JavaScript module and a JSON file. All local previews run with the operator’s account permissions. Use trusted games only.

**WebGL** is opt-in for ordinary HTML games. Add `--webgl` when wrapping a build that needs a WebGL context. This uses the same `--web` installation. The [WebGL 2 example](../tools/window_fixtures/webgl/shader.js) compiles a vertex and fragment shader and changes a uniform after each key press. Larger 3D exports, optional extensions and long loading sequences need their own checks. Verify the opening image and a move before sharing.

```sh
./ptm wrap-game ../my-game/dist ../gl-build --webgl
./ptm certify ../gl-build
```

For **Godot 4 Web**, export with the Compatibility renderer and **Thread Support** off. Use the standard HTML shell and keep its uncompressed files together. The builder recognizes the matching HTML, Godot 4 pack and WebAssembly module and enables WebGL. The launcher waits for the Godot loading overlay to disappear before showing the window. The guest gets 1 GiB of memory. The opening delay defaults to 2100 ms after the overlay clears, with 500 ms per move. A threaded build or a custom loader may need a different export.

```sh
./ptm wrap-game ../exports/web ../web-game --title "My Game"
./ptm certify ../web-game
```

For **Phaser 3**, bundle the library locally and choose `type: Phaser.CANVAS` or `type: Phaser.WEBGL` with `--webgl`. The [Phaser 3.90 example](../tools/window_fixtures/phaser/game.js) uses the engine’s keyboard events, game objects and renderer. To check both renderers against your own copy, point this command at the browser distribution. The test copies it into a temporary game folder.

```sh
.venv/bin/python -m tools.window_test --hardware --frameworks phaser phaser-webgl \
  --phaser-js ../my-game/node_modules/phaser/dist/phaser.min.js
```

For **Three.js**, include the local modules in your build and wrap it with `--webgl`. The [r180 example](../tools/window_fixtures/three/scene.js) renders two boxes through an orthographic camera. The front box must hide the second one before and after a handback. The check uses a local copy of the library.

```sh
.venv/bin/python -m tools.window_test --hardware --frameworks three \
  --three-build ../my-game/node_modules/three/build
```

For **WebAssembly**, include the uncompressed `.wasm` file beside your JavaScript. Use `--webgl` only if the renderer needs it. The [WebAssembly example](../tools/window_fixtures/wasm/board.js) calls `WebAssembly.instantiateStreaming` and keeps its position in [compiled C](../tools/window_fixtures/wasm.c). To build the test module install Clang and its WebAssembly linker (`clang` and `lld` on Ubuntu). Prebuilt games don't need a compiler for their WebAssembly assets.

```sh
.venv/bin/python -m tools.window_test --hardware --frameworks wasm
```

Use a self-contained build. Check larger exports on the worker before sharing. Test each project, especially larger games and builds with custom browser loaders. Some require specific response headers, browser services, more memory or input devices that this profile doesn't provide.

## What one turn means

After the window appears, the game runs for `--startup-ms` (550 by default). Increase this for a splash screen. Each input holds a key or mouse button for `--press-ms` (45 by default) and runs the game for `--step-ms` (260 including the press). WebGL and Godot 4 Linux exports default to 2100 ms at startup and 360 ms per move. The adapter samples frames while the game runs and stops the process group between inputs. Choose a step long enough to finish a move and accept the next input. The game can still see elapsed wall time on resume.

For a turn-based game that rests between moves, try `--step-ms 950 --settle-ms 84`. This gives a busy machine up to 950 ms to finish. Once the input is released and the game has visibly responded, the adapter can stop early after 84 ms of unchanged samples. A delayed first paint cannot end a turn early. No visible change, a blinking cursor or constant motion can use the full interval. Use fixed steps for games that depend on the clock or pause in the middle of a move. The optional quiet interval must be at least 50 ms and fit between release and the end of the step.

The default window uses software rendering inside the guest. With `--webgl`, WebKit can choose its own graphics driver inside Virtax. This does not guarantee hardware acceleration for a particular game. The adapter presents the captured pixels through the Virtax VirGL monitor in both cases. Use the [native OpenGL kit](../sdk/README.md) for direct GPU rendering, explicit scores, wins, reproducible starting variants or portable input replays.

For games that scroll or redraw the whole window, rebuild older bundles with `wrap-game` to pick up the adapter that releases old presentation resources between moves. Try a full turn with `certify --moves` before sharing. A large graphics history created by the game itself can still exceed the worker's capture limit.

`certify` tries each button on a separate fork, captures a return, destroys the player, continues the return, checks replay from the shared snapshot and verifies the untouched original. Check that the intended buttons changed the picture. Window verification compares visible pixels. Matching pictures cannot guarantee that every hidden variable matches. Games with random timers, loading screens or continuous animation may fail exact replay even when a fork restores correctly.

For an optional local check install `xvfb`, `xkb-data` and the selected runtime on your Linux machine, then use `./ptm certify ../my-build --preview`. Preview runs the game as your user and reconstructs a position by replaying inputs. The private display provides no security sandbox. Use Virtax to test real machine forks.

## Play Beacon Bay

Open [Beacon Bay](../examples/beacon-bay/index.html) in a browser to play locally. Tap a dial to rotate it clockwise. Light flows from the star through matching channels. When all three lighthouses shine, choose **Next bay**. You can solve all three bays within one 16-move player turn. A click on **Undo** or **Next bay** also uses a move.

Run `./ptm run --example beacon-bay` on a prepared worker or `./ptm preview --example beacon-bay` with WebKitGTK installed locally. To keep and certify the same build, use these commands.

```sh
./ptm setup --web
./ptm wrap-game examples/beacon-bay .build/beacon-bay --title "Beacon Bay" \
  --challenge "Turn the dials to light all three lighthouses. Tap a dial to rotate it clockwise." \
  --tap --press-ms 12 --step-ms 950 --settle-ms 84 --startup-ms 950
./ptm certify .build/beacon-bay --moves 335x220,535x400,735x580
./ptm run --game .build/beacon-bay
```

The test taps land on actual dials. The default probe at the center of the window would miss them. From a source checkout, run `.venv/bin/python -m tools.beacon_test --hardware` to play on a phone-sized screen, check the moving frames and finish a returned game in the studio. Omit `--hardware` for local preview.

## Play Bankshot

[Bankshot](../examples/bankshot/main.py) is a standalone Pygame game. It has no studio imports, network connection or save hooks. Play it directly in a desktop session with `python3 examples/bankshot/main.py` after installing Pygame. Run `./ptm run --example bankshot` on a prepared worker or `./ptm preview --example bankshot` with Pygame installed locally. To keep and certify the same build, use these commands.

```sh
./ptm wrap-game examples/bankshot .build/bankshot --title Bankshot \
  --challenge "Collect all three gold rings. Swipe to set shot power, tap to aim, or use the arrows." \
  --drag --control Left=Left --control Up=Up --control Right=Right --control Down=Down \
  --press-ms 100 --step-ms 620 --settle-ms 90 --startup-ms 880
./ptm certify .build/bankshot --require-change
./ptm run --game .build/bankshot
```

Swipe anywhere in the direction you want the puck to move. Shorter swipes give it a smaller push. You can also tap a target or use the arrows for a full push. The red bumpers kick it back. The marks behind the puck show where it came from. A new shot adds to its remaining speed. Touch all three gold rings to finish. The next shot starts a fresh table. You can hand over an unfinished game at any time after your first shot.

For local play through the browser, use `./ptm preview --game .build/bankshot`. Run `.venv/bin/python -m tools.motion_test --game .build/bankshot --hardware` to check moving frames on Virtax in a desktop and phone-sized browser.

## Reproduce the framework checks

The [framework test](../tools/window_test.py) renders one square with identical coordinates in Pygame, LÖVE, Godot 3, HTML5 Canvas, WebGL 2, SDL2 and GLFW. Optional profiles cover Godot 4 Linux and Web exports, Phaser 3 in both Canvas and WebGL, Three.js and WebAssembly. Each program uses its own event loop. The test computes the expected RGB image independently, then checks all 921,600 pixels at the start, after each of four independent moves, at handback and after a move in the restored game. It also requires a successful replay and unchanged source.

Install `libsdl2-dev` and `libglfw3-dev` to compile the two native probes. To try just one framework, append `--frameworks pygame`. Use `--frameworks love love-archive` to test the same game as source and as a packaged release. The local command needs the corresponding host runtimes. On Ubuntu these include `python3-pygame`, `love` and `godot3-runner`.

```sh
.venv/bin/python -m tools.window_test
.venv/bin/python -m tools.window_test --hardware
.venv/bin/python -m tools.window_browser --hardware
```

To include Godot 4, export the [probe project](../tools/window_fixtures/godot4/project.godot) once and use those same files on both backends. The test used the [Godot 4.5.1 editor and matching export templates](https://godotengine.org/download/archive/4.5.1-stable/). Run the editor on a temporary copy so the import cache stays out of the project.

```sh
work=$(mktemp -d)
cp -R tools/window_fixtures/godot4 "$work/probe"
mkdir "$work/linux" "$work/web"
godot --headless --path "$work/probe" --import
godot --headless --path "$work/probe" --export-release Linux "$work/linux/probe.arm64"
godot --headless --path "$work/probe" --export-release Web "$work/web/index.html"
.venv/bin/python -m tools.window_test --frameworks godot4 godot4-web --godot4-exports "$work"
.venv/bin/python -m tools.window_test --hardware --frameworks godot4 godot4-web --godot4-exports "$work"
```

The separate reports are in `.build/windows-preview` and `.build/windows-gpu`. Run `.venv/bin/python -m tools.window_report` to compare them. Use clean output folders and run the same selection on each backend. The comparison checks the build hashes, renderers, input route, reference pixels, replay and continued play. For custom output folders pass `--preview DIR --hardware DIR`.

The [recorded results](evidence/windows/frameworks.json) include the build hashes and reference pixels for all 13 configurations on both backends. These are small compatibility probes. For a real project, run `certify` against the exact build you plan to share.

The browser check uses a six-button Pygame build and a one-seat studio. It verifies custom letter keys, number shortcuts, Space, Enter, note entry, the returned picture and the stream verdict. Run it with `--engine chromium`, `--engine firefox` or `--engine webkit` after installing Playwright browsers.

From a source checkout, run `.venv/bin/python -m tools.tap_test --hardware` for a 4:3 Pygame window or add `--web` for a tap-only Canvas game. Both check the actual monitor after keyboard aiming, mouse clicks, phone touches, expansion, handoff and takeover. Add `--drag` to exercise a mouse drag, keyboard pick-up and drop, and cancellation. Chromium also checks a touchscreen drag. Omit `--hardware` for local preview.
