# Credits and dependencies

## Project work

Virtax Gaming includes the application, games, art, controls and [native game kit](../sdk/README.md). In the source checkout, `game/art.py` draws Neon Quay’s atlas with Pillow. The game renders its harbor and tide with OpenGL. [Startrail](../examples/startrail/game.c) draws the board with [its own shader](../examples/startrail/board.frag). The [Signal Cove starter](../examples/signal-cove/game.c) uses a [procedural lighthouse scene](../examples/signal-cove/board.frag). All three games use zlib to check which frame has reached the virtual monitor.

The silent walkthrough in the source checkout uses browser footage of Neon Quay and Startrail, captions and diagrams assembled by `tools/capture.py` and `tools/film.py`. The video and production tools stay in the checkout so the runtime package remains small.

## Overwatch footage

The [Practice Range clip](evidence/windows/overwatch.mp4) and [preview frame](evidence/windows/overwatch.webp) come from a player’s recording of Blizzard Entertainment’s *Overwatch* through Gamecast. They document the [GB10 host test](../tools/windows/README.md#overwatch-gameplay-on-the-gb10). The project’s Apache-2.0 license does not cover the game or its artwork.

## Virtualization and system software

The hardware path depends on the [ARM64 and GPU extension](https://github.com/wezn/virtax-arm64/tree/6610f78951aa64ce126cb9f5f3f38c50701b6a93) of [Virtax by boxd](https://github.com/boxd-sh/virtax/tree/14030a010765b74c2474b1cccd3e19fa637a1df0). The installation uses Linux/KVM, Ubuntu, the NVIDIA driver, VirGL, Mesa, EGL, GBM, OpenGL and DRM. The host worker, driver, guest image, offline package archive, VM captures and renderer binaries remain outside this application repository. Consult the associated repositories and packages for their terms.

The Python application uses aiohttp, Pillow, [Prometheus client](https://prometheus.github.io/client_python/) for metrics and [Segno](https://segno.readthedocs.io/) for local QR generation. Development and testing use pytest, pytest-asyncio, Ruff, clang-format, Playwright, Chromium and [ZXing-C++](https://github.com/zxing-cpp/zxing-cpp) to verify scannable broadcast frames. See [pyproject.toml](../pyproject.toml) and [uv.lock](../uv.lock). Additional tools for reproducing the HTTPS check and the film include Caddy, OpenSSL and FFmpeg.

The optional offline release includes the unmodified Python runtime wheels selected with [packaging](https://github.com/pypa/packaging) and uv. Find the exact versions in `wheelhouse/requirements.txt` and the corresponding package metadata and license files in each wheel's `.dist-info` directory. The source repository contains no vendored wheels.

The optional Godot 4 checks use the [Godot 4.5.1 editor and export templates](https://godotengine.org/download/archive/4.5.1-stable/). The included probe contains the project source and export settings. Supply the editor and templates locally to build it.

The optional [desktop app](../clients/native/INSTALL.md) bundles unmodified wheels of aiohttp, Pillow and their dependencies, with each license in its `.dist-info` folder. `/usr/share/doc/virtax-gaming-desktop/copyright` lists the versions. It uses the system's Python, FFmpeg, SDL 2, Opus and OpenGL. Its covers are the project's own artwork.

## Bundled fonts

The browser serves Latin WOFF2 files locally. Each is distributed under the SIL Open Font License 1.1, included beside the font.

| Family | Copyright | Source package | Included license |
| --- | --- | --- | --- |
| Space Grotesk | 2020 The Space Grotesk Project Authors | [@fontsource-variable/space-grotesk 6.0.1](https://www.npmjs.com/package/@fontsource-variable/space-grotesk/v/6.0.1) | [Text](../web/fonts/space-grotesk-LICENSE.txt) |
| Manrope | 2018 The Manrope Project Authors | [@fontsource-variable/manrope 6.0.0](https://www.npmjs.com/package/@fontsource-variable/manrope/v/6.0.0) | [Text](../web/fonts/manrope-LICENSE.txt) |
| IBM Plex Mono | 2017 IBM Corp., reserved font name Plex | [@fontsource/ibm-plex-mono 6.0.1](https://www.npmjs.com/package/@fontsource/ibm-plex-mono/v/6.0.1) | [Text](../web/fonts/ibm-plex-mono-LICENSE.txt) |

The original Virtax Gaming project is licensed under the [Apache License 2.0](../LICENSE). See the [notice](../NOTICE). Third-party terms apply to their respective components, including the fonts above. The separate Virtax worker retains its [own licenses](https://github.com/wezn/virtax-arm64/blob/main/LICENSE).
