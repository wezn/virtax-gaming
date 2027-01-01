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
| audio | The hit sound arrives in the player's audio stream, and again for each of three clicks after a silence. `sound_ms` is the delay from click to sound. `input_ms` is the median and longest of 20 delays from a key to the first picture that shows it, read at 60 fps without an encoder or network |
| sustained | The picture stays correct and keeps moving for the whole `--seconds` interval |
| exit | Escape ends the game normally and its save file is complete |
| relaunch | A fresh VM starts without the previous save |

A result names the last stage that passed and the reason the next one failed. The game's own error comes first, followed by a missing DLL or an unimplemented Windows function. Frame times come from the game's clock around each completed present. They exclude the encoder, network and browser. `low_1_fps` is the average rate over the slowest 1% of frames, and the first frame is left out.

Three negative controls must stop at the window stage. One lacks an asset, one imports a DLL that does not exist and one claims to be an ARM64 program.

## Results

Tested on 1 January 2027 on the NVIDIA GB10 with Box64 v0.4.4, Wine Staging 11.0, DXVK 3.2.1, vkd3d-proton 3.2 and Mesa 26.3.3. Every row ran once with 5 seconds of sustained play.

| Fixture | Last stage | Result |
| --- | --- | --- |
| Direct3D 11, x64 | relaunch | Works |
| Direct3D 11, x86 | relaunch | Works |
| Direct3D 10, x64 | relaunch | Works |
| Direct3D 9, x64 and x86 | relaunch | Works |
| Direct3D 8, x86 | relaunch | Works |
| DirectDraw 7, x86 | relaunch | Works, drawn in software |
| OpenGL 3.3, x64 and x86 | relaunch | Works |
| Direct3D 12, x64 | relaunch | Works |
| Vertical sync on: Direct3D 12 and 11 x64, Direct3D 9 x86, OpenGL x64 | relaunch | Works at a steady 60 fps |
| Missing asset | boot | Stops as expected and names the file |
| Missing DLL | boot | Stops as expected and names the DLL |
| ARM64 program | boot | Stops as expected |

OpenGL reaches the GPU through Mesa's Zink driver and the same Vulkan device as DXVK. DirectDraw stays on Wine's software renderer, so 3D games for Direct3D 7 and older are not covered.

DXVK draws every Direct3D 8 to 11 row and vkd3d-proton draws Direct3D 12, for x64 games only. The offline builder installs these DLLs once in the shared template, so an imported game needs none of its own. A DLL that a game ships next to its executable still wins.

The virtual display has no vertical sync of its own. Mesa copies each picture to it in software, never reports one as shown and does not hold a game to the refresh rate. Direct3D games with vertical sync on would freeze after a few frames. [present.c](present.c) is a small Vulkan driver in front of Mesa's that hides the unusable wait and holds such games to 60 fps, the refresh rate Windows reports. Games with vertical sync off are not held. Set `VIRTAX_REFRESH_HZ` in the guest to try another rate.

Without vertical sync, the median frame took 8.3 ms at the fixtures' 120 fps limit, with a 99th percentile of 8.8 to 10.1 ms. With it, the median was 16.7 ms and the 99th percentile 17.1 to 17.4 ms. Input took a median of 16 to 33 ms to show without vertical sync and 17 to 49 ms with it. The slowest frame is always one of the first: 17 to 53 ms, or 541 ms for Direct3D 8. Sound arrived 61 to 97 ms after a click.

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

## Start and memory

An imported game now starts while the VM checks its GPU. That check is a small native program instead of a Windows one. Direct3D itself is tested once, when the template is built. Wine's PlugPlay and Eventlog services start only if something asks for them. The service manager, drive information, COM and the virtual mouse and keyboard stay.

| Imported x64 tour, two runs each | Before | Now |
| --- | --- | --- |
| VM start to connected game, s | 6.33, 6.37 | 4.25, 4.32 |
| Guest memory in use after two seconds, MiB | 1,024, 1,047 | 872, 922 |

### Box64 and ARM64 Wine

The optional [Range runtime](RANGE.md) runs the same x64 code with ARM64 Wine, FEX and ARM64X DXVK. It accepts only the built-in range. For this comparison the tour ran in the range's guest under both runtimes, with four CPUs, 4 GiB and no shader cache of its own. Three interleaved runs each, medians, before the faster start above.

| | Box64 | ARM64 Wine and FEX |
| --- | --- | --- |
| Guest boot to loaded game, s | 4.8 | 1.4 |
| Peak guest memory, MiB | 1,030 | 289 |
| Guest CPU, of four | 39% | 33% |
| Game and draw calls, median ms | 1.57 | 1.30 |
| Median frame, ms | 8.33 | 8.34 |
| 99th percentile frame, ms | 9.4 | 8.9 |
| Average of the slowest 1%, fps | 95 | 97 |
| Slowest frame in any run, ms | 24 | 55 |

The sampled pictures were identical in all six runs. ARM64 Wine is not an option for imported games yet. Its runtime has no 32-bit, Direct3D 8 to 10, Direct3D 12 or OpenGL parts, and it leaves out the services that list the mouse and keyboard to games.

### Cold and warm shaders

Two interleaved runs each of the tour with `shader_cache` off and on showed no clear difference in the first frame (125 to 129 ms and 122 to 134 ms on x64) or the 99th percentile. The host driver keeps its own pipeline cache between VMs, which may hide the effect of a first ever launch. The cache costs about 12.5 s once per game build and about 1.1 s in each start.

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
| Platformer 3D, a Godot 4.8 demo, x64 | Direct3D 12 and Vulkan | Walked through the level at 60 fps, with sound |
| Truck Town and Voxel, Godot 4.8 demos, x64 | Direct3D 12 | Menus by keyboard at 60 fps. No level was started |
| GZDoom 4.14.2 with Freedoom, x64 | OpenGL | Started a level, walked and fired, with sound |
| Xonotic 0.8.6, x64, 1.2 GB | OpenGL | Menu, sound and a recorded match |
| OpenArena 0.8.8, x86 | OpenGL | Menus by keyboard, with sound. No match was started |
| OpenTTD 14.1 with OpenGFX, x64 | GDI or OpenGL | Title screen with its animated map. No sound set was installed |

## Add a fixture

[course.c](fixtures/course.c) holds the shared game. A backend implements the six drawing functions in [course.h](fixtures/course.h). Add it to [build.sh](fixtures/build.sh) and to `CASES` in [compat.py](../launcher/compat.py). Fixtures must stay original, offline and free of third-party content.
