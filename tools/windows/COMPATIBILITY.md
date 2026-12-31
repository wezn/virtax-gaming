# Windows game compatibility

This matrix boots small, original Windows programs in disposable Virtax VMs through the same import, video, input and audio paths as the private library. It shows which kinds of games the portable runtime can play and where the others stop.

## Run the matrix

Use an idle, [prepared VM host](../../examples/launcher/VM-GAMES.md#prepare-a-host). The first build downloads Ubuntu's MinGW headers and import libraries into `.build/compat`. The fixtures need no installer, account or network.

```bash
bash tools/windows/venus-build.sh
bash tools/windows/fixtures/build.sh
.venv/bin/python -m tools.launcher.compat --out .build/compat/results.json --logs .build/compat/logs
```

Name one or more cases to run only those. The command exits with a nonzero status unless every case ends as expected. Guest logs of games that stopped are kept in the `--logs` directory, with a snapshot if the picture was wrong. Keep them private when testing your own games.

## What each stage proves

| Stage | Requirement |
| --- | --- |
| import | The worker is ready and the selected files are packed |
| boot | A new VM accepts the files |
| window | The game is running, its assets load and a window is on screen |
| picture | Eight reference colors and a patch from the backend's own drawing path are correct in the video, and the picture moves |
| controls | Space reaches the window and DirectInput, then releases. Relative mouse movement and a click arrive |
| audio | The hit sound arrives in the player's audio stream, and again for each of three clicks after a silence. `sound_ms` is the delay from click to sound |
| sustained | The picture stays correct and keeps moving for the whole `--seconds` interval |
| exit | Escape ends the game normally and its save file is complete |
| relaunch | A fresh VM starts without the previous save |

A result names the last stage that passed and the reason the next one failed. The game's own error comes first, followed by a missing DLL or an unimplemented Windows function. Frame times come from the game's clock around each completed present. They exclude the encoder, network and browser. `low_1_fps` is the average rate over the slowest 1% of frames, and the first frame is left out.

Three negative controls must stop at the window stage. One lacks an asset, one imports a DLL that does not exist and one claims to be an ARM64 program.

## Results

Tested on 31 December 2026 on the NVIDIA GB10 with Box64 v0.4.4, Wine Staging 11.0, DXVK 3.2.1 and Mesa 25.2.8. Every row ran once with 5 seconds of sustained play.

| Fixture | Last stage | Result |
| --- | --- | --- |
| Direct3D 11, x64 | relaunch | Works |
| Direct3D 11, x86 | relaunch | Works |
| Direct3D 10, x64 | relaunch | Works |
| Direct3D 9, x64 and x86 | relaunch | Works |
| Direct3D 8, x86 | relaunch | Works |
| DirectDraw 7, x86 | relaunch | Works, drawn in software |
| OpenGL 3.3, x64 and x86 | relaunch | Works |
| Direct3D 12, x64 | window | `D3D12CreateDevice` fails |
| Missing asset | boot | Stops as expected and names the file |
| Missing DLL | boot | Stops as expected and names the DLL |
| ARM64 program | boot | Stops as expected |

OpenGL reaches the GPU through Mesa's Zink driver and the same Vulkan device as DXVK. DirectDraw stays on Wine's software renderer, so 3D games for Direct3D 7 and older are not covered.

DXVK draws every Direct3D 8 to 11 row. The offline builder installs its x64 and x86 DLLs once in the shared template, so an imported game needs none of its own. A DLL that a game ships next to its executable still wins.

The median frame took 8.3 ms at the fixtures' 120 fps limit, with a 99th percentile of 8.9 to 12.0 ms. The slowest frame is always one of the first: 19 to 103 ms, or 557 ms for Direct3D 8. Sound arrived 61 to 90 ms after a click.

These programs draw simple scenes. A passing row shows that the graphics API, input, sound and lifecycle work together. It does not establish that a particular commercial game runs. Anti-cheat, online services, .NET and installers are outside this matrix.

## Frame times

[frames.py](../launcher/frames.py) flies a fixed 20-second path through a generated city in a fresh VM. Each frame moves 4,096 objects on three threads and draws those in view. Materials and textures appear along the way, always in the same frame. The game's clock times every frame and the tool names what happened in the slow ones. Pictures sampled at eight points are compared between runs.

```bash
.venv/bin/python -m tools.launcher.frames --runs 3 --out .build/compat/frames.json
```

Three interleaved runs of each setting on the GB10, 31 December 2026. The path is limited to 120 fps, so an ideal frame takes 8.3 ms.

| | x86 before | x86 now | x64 before | x64 now |
| --- | --- | --- | --- | --- |
| Median, ms | 8.77 | 8.34 | 8.33 | 8.33 |
| 99th percentile, ms | 20.8 | 9.8 | 11.8 | 9.2 |
| Average of the slowest 1%, fps | 37 | 83 | 77 | 104 |
| Slowest frame in any run, ms | 92 | 41 | 19 | 16 |
| Frames over 12.5 ms, of about 7,170 | 348 | 9 | 43 | 4 |
| Game and draw calls, median ms | 4.0 | 2.3 | 2.4 | 1.5 |

Rows show the median of the three runs unless they say otherwise. Two causes explain almost all of the slow frames:

- **Two virtual CPUs.** The game's threads, DXVK, the X server and the capture competed for them. Imported games now get four.
- **DXVK's 32-bit memory saving.** It discards pipeline libraries that are not in use, then blocks the next frame that needs one. This saves address space in a real 32-bit process. Under Wine these libraries are on the 64-bit side, so the runtime turns it off.

The first two frames are still slow while the first pipelines are built. Loading a texture on the game's main thread also still costs the frame that does it.

## Try your own game

This opens one offline game with the same rules as a library entry, sends scripted input and saves snapshots. It never decides that a game is playable. Look at the pictures and keep them private.

```bash
.venv/bin/python -m tools.launcher.title /opt/my-games/glider/Glider.exe --include Data settings.ini \
  --seconds 30 --steps 5:Enter,8:shot,10:KeyW*2,13:click,15:shot --out .build/compat/glider
```

These freely licensed games were tried this way, once or twice each, on the same day. They are not part of this repository.

| Game | API | Seen |
| --- | --- | --- |
| Chocolate Doom 3.1.0 with Freedoom, x64 and x86 | Direct3D 9 through SDL 2 | Started a level, walked and fired, with sound |
| GZDoom 4.14.2 with Freedoom, x64 | OpenGL | Started a level, walked and fired, with sound |
| Xonotic 0.8.6, x64, 1.2 GB | OpenGL | Menu, sound and a recorded match |
| OpenArena 0.8.8, x86 | OpenGL | Menus by keyboard, with sound. No match was started |
| OpenTTD 14.1 with OpenGFX, x64 | GDI or OpenGL | Title screen with its animated map. No sound set was installed |

## Add a fixture

[course.c](fixtures/course.c) holds the shared game. A backend implements the six drawing functions in [course.h](fixtures/course.h). Add it to [build.sh](fixtures/build.sh) and to `CASES` in [compat.py](../launcher/compat.py). Fixtures must stay original, offline and free of third-party content.
