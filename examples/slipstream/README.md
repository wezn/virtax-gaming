# Slipstream · Copper Strait

Fly a 24-gate time trial over the water. Keep the center sight inside each turquoise ring as you cross its plane. Gold rings mark the route ahead. A green flash means you scored. Red means you missed.

[Watch the guest video](../../docs/evidence/slipstream/flight.mp4) · [Inspect six browser runs](../../docs/evidence/slipstream/gb10.json)

## Fly on a local Virtax GPU worker

Use a source checkout with the [game build tools and GPU worker](../../docs/setup.md) configured. The host needs FFmpeg with working `av1_nvenc` support, an NVIDIA GPU with AV1 encoding and Chromium with AV1 WebCodecs. The worker needs VirGL, display, the staged Mesa packages and `vx machine tunnel`. Run these commands from the repository root.

```sh
make -C examples/slipstream
.venv/bin/python -m tools.slipstream
```

Open <http://localhost:7910> or <http://127.0.0.1:7910> on the same computer after the renderer starts. Use **R** to start or restart, **WASD** or **arrows** to steer and **Space** to boost. Releasing a key stops acceleration in that direction. The craft keeps flying forward. Hold boost to shorten the time between gates. The course ends after 24 gates. Score counts successful crossings. The finish timer measures elapsed browser time from the first playing frame to the finish frame.

One local browser has control at a time. Each connection lasts up to 15 minutes. Reloading starts a new flight. Stop the server with Ctrl-C to release its VM. Use `--port` to select a different loopback port. Use `--probe` in place of serving to run 180 guest frames with scripted inputs and inspect the graphics journal.

## What runs where

- The C game runs in an offline Linux ARM64 guest. Its OpenGL fragment shader draws the canyon, water, sky, gates and cockpit. It presents to the Virtax monitor at a target of 60 Hz. The GPU also encodes video on the host.
- The browser sends a sequence number and a complete held-key mask over a WebSocket. The relay forwards them to the game over one persistent Virtax tunnel. The guest reports which input it used for each frame.
- The relay matches the report to a 16-pixel frame number in the actual monitor image, replaces the strip with adjoining pixels and sends RGB to FFmpeg through a socket pair. NVIDIA NVENC produces low-delay AV1. Chromium decodes with WebCodecs and draws to a canvas. The browser adds score and status.
- The relay allows up to eight unacknowledged frames. If the browser stalls, capture waits while simulation continues. It resumes at the latest screen. This preserves the encoded frame dependencies.

This experiment uses a dedicated VM and game protocol. It has no audio, remote matchmaking, adaptive bitrate, controller support, turn handback or mid-flight fork UI. It does not add real-time controls to arbitrary window games. Keep the listener local. The trusted guest and loopback relay are unsuitable for public multi-tenant hosting.

## Reproduce the measurement

With the server running and the seat empty, use the project's Playwright Chromium installation.

```sh
.venv/bin/python -m tools.slipstream_test
.venv/bin/python -m tools.slipstream_test --limited
```

Each run sends 50 key transitions. The second command routes Chromium through a loopback proxy with 40 ms of delay and 10 Mbps in each direction. There is no packet loss or jitter simulation. The proxy adds serialization time. The report counts input sequences seen on drawn frames. The guest can consume several events in one tick and the relay can skip a screen, so some transitions have no independent latency sample.

Key-to-canvas time starts at the browser key handler and ends when the matching decoded frame has been submitted with `drawImage`. It excludes the physical keyboard, display scanout and panel response. Frame rate counts canvas draws. Capture includes waiting for the monitor, encode includes sending pixels and waiting for FFmpeg output, and decode includes browser scheduling and canvas submission. These stages overlap. The clip is the guest video from a separate scripted flight, transcoded to H.264 for playback. It excludes browser overlays.

## GB10 results

The two local runs on [worker d58db7187](https://github.com/wezn/virtax-arm64/commit/d58db7187) drew 59.33 and 59.74 frames per second. Both measured 29.9 ms median key-to-canvas latency. The corresponding 95th percentiles were 47.7 and 34.5 ms. We observed 99 of 100 input sequences individually. On the simulated link all 50 were observed, with 55.58 fps and 150.2 ms median latency.

The earlier worker `2bc04c114` waited 15 ms after a capture. The [change now in the pinned worker](https://github.com/wezn/virtax-arm64/commit/d58db7187) counts readback toward the 15 ms interval and reserves at least 4 ms for the guest after a long readback. With the same relay, local median monitor request time was 16.18–16.28 ms on the original worker and 2.23–2.43 ms on the branch. The end-to-end median improved less because a request can spend part of its wait before the next image exists. These are short single-player runs on a shared host. They do not establish performance across the internet or capacity per GPU.

## In the launcher

The launcher runs a second build of the same game, `game-1080`. It draws
1920 × 1080 and the host reads the monitor as NV12 through the worker's `N`
command. Build both the game and a matching private monitor helper with:

```sh
make -C examples/slipstream gamecast VIRTAX="$VIRTAX_SRC"
.venv/bin/python -m tools.launcher.vm_check --game slipstream --prepare
```

Run both commands again after updating. Until then the launcher reports that Slipstream
needs setup. A flight saved with an earlier build cannot be loaded in the new one.

## Opt-in Gamecast player

After building the flight game, run `.venv/bin/python -m tools.gamecast --source flight --port 7922`. This boots a fresh offline Virtax VM. The private URL appears in `.build/slipstream/link` after guest startup. Keep the link private. Open it in Chromium on localhost, click Start flight and use the controls above. The compact player shares its connection and video UI with the Windows stream. The standalone flight guest retains its 720p60 video, keyboard protocol and silent audio path. The original Slipstream viewer carries the full race HUD.

With the player disconnected, run `.venv/bin/python -m tools.gamecast_test --source flight` for a browser check of frame delivery and guest input acknowledgements. Ctrl-C in the server terminal releases this VM and removes its link.
