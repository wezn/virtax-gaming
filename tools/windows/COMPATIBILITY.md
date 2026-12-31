# Windows game compatibility

This matrix boots small, original Windows programs in disposable Virtax VMs through the same import, video, input and audio paths as the private library. It shows which kinds of games the portable runtime can play and where the others stop.

## Run the matrix

Use an idle, [prepared VM host](../../examples/launcher/VM-GAMES.md#prepare-a-host). The first build downloads Ubuntu's MinGW headers and import libraries into `.build/compat`. The fixtures need no installer, account or network.

```bash
bash tools/windows/venus-build.sh
bash tools/windows/fixtures/build.sh
.venv/bin/python -m tools.launcher.compat --out .build/compat/results.json --logs .build/compat/logs
```

Name one or more cases to run only those. The command exits with a nonzero status unless every case ends as expected. Guest logs of games that stopped are kept in the `--logs` directory. Keep them private when testing your own games.

## What each stage proves

| Stage | Requirement |
| --- | --- |
| import | The worker is ready and the selected files are packed |
| boot | A new VM accepts the files |
| window | The game is running, its assets load and a window is on screen |
| picture | Eight reference colors and a patch from the backend's own drawing path are correct in the video, and the picture moves |
| controls | Space reaches the window and DirectInput, then releases. Relative mouse movement and a click arrive |
| audio | The hit sound arrives in the player's audio stream |
| sustained | The picture stays correct and keeps moving for the whole `--seconds` interval |
| exit | Escape ends the game normally and its save file is complete |
| relaunch | A fresh VM starts without the previous save |

A result names the last stage that passed and the reason the next one failed. The game's own error comes first, followed by a missing DLL or an unimplemented Windows function. Frame times come from the game's clock around each completed present. They exclude the encoder, network and browser. `low_1_fps` is the average rate over the slowest 1% of frames, and the first frame is left out.

Three negative controls must stop at the window stage. One lacks an asset, one imports a DLL that does not exist and one claims to be an ARM64 program.

## Results

Tested on 31 December 2026 on the NVIDIA GB10 with Box64 v0.4.4, Wine Staging 11.0 and DXVK 3.2.1. Each fixture ran once with 5 seconds of sustained play.

| Fixture | Last stage | Result |
| --- | --- | --- |
| Direct3D 11, x64 | relaunch | Works |
| Direct3D 11, x86 | window | No graphics device |
| Direct3D 10, x64 | window | Wine does not implement `DXGID3D10CreateDevice` next to DXVK's DXGI |
| Direct3D 9, x64 and x86 | window | `Direct3DCreate9` fails |
| Direct3D 8, x86 | window | `Direct3DCreate8` fails |
| DirectDraw 7, x86 | controls | Draws in software. No sound arrived |
| OpenGL 3.3, x64 and x86 | window | No OpenGL pixel format |
| Direct3D 12, x64 | window | `D3D12CreateDevice` fails |
| Missing asset | boot | Stops as expected and names the file |
| Missing DLL | boot | Stops as expected and names the DLL |
| ARM64 program | boot | Stops as expected |

These programs draw simple scenes. A passing row shows that the graphics API, input, sound and lifecycle work together. It does not establish that a particular commercial game runs. Anti-cheat, online services, .NET and installers are outside this matrix.

## Add a fixture

[course.c](fixtures/course.c) holds the shared game. A backend implements the six drawing functions in [course.h](fixtures/course.h). Add it to [build.sh](fixtures/build.sh) and to `CASES` in [compat.py](../launcher/compat.py). Fixtures must stay original, offline and free of third-party content.
