# Virtax Gaming desktop experiments

This optional Linux client lives entirely in this directory. The normal
[VM library](../../examples/launcher/VM-GAMES.md) runs in the browser as before.
The server, worker and release package need no extra dependencies.

## Build on Linux

Use CPython 3.12 or 3.13, uv, a C11 compiler, pkg-config, SDL 2.0.18 or later,
libopus, FFmpeg with libdav1d and the H.264 decoder, and the corresponding
development headers. The software fixtures also need FFmpeg's libaom and
libx264 encoders. On Ubuntu 24.04 the packages are `build-essential pkg-config
libsdl2-dev libopus-dev libavcodec-dev libavutil-dev libswscale-dev ffmpeg`.

From the repository root, as a regular user, run

```sh
uv sync --locked
make -C clients/native
make -C clients/native test lint
.venv/bin/python -m clients.native.replay --frames 60
```

The Python entry points use the repository's locked dependencies and load
`clients/native/.build/media.so` by its location. Rebuild it after updating.
`make -C clients/native clean` removes this build product.

## Offline test

The replay command generates a moving 720p test pattern with alternating
dark and light markers. It passes FFmpeg's output through the launcher's
actual IVF and Annex B packet readers, wraps the payloads in VM messages
and checks the marker on every decoded RGB surface. No sign-in, VM, GPU,
personal library, recording or sound device is needed. The tests also
exercise a dummy SDL window and sound device, both video headers, encoder
changes, malformed messages, PCM and Opus.

The smoke test's unpaced median includes parsing, a padded packet copy,
software decoding and conversion to an offscreen SDL surface. Frames are
submitted one at a time. It excludes fixture creation, transport, display
synchronization and scanout. It cannot establish input latency.

The desktop rendering path uploads YUV420P or NV12 to an SDL texture and
uses a letterboxed viewport. The ordinary hardware decoder path downloads
frames before upload. Copy counters cover explicit payload bytes and
exclude padding, driver-internal work and any implicit SDL conversions.
Stage timers measure calls on the CPU. A returned draw or present call
does not establish when light reached a viewer.
