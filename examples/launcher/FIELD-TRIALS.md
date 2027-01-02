# Measure a game on a separate client

The previous [viewer measurements](../../clients/native/MEASUREMENTS.md) and
[VM trials](../../clients/native/VM-TRIALS.md) draw offscreen on the host.
They tell us how much work each client does before returning from a draw
call. They cannot tell us when a key press changes a physical screen.

Use this test kit in two disposable checkouts of the same commit. It opens
one test game at a time. Keep actual device and link results pending until a
second device is available. The kit never captures a desktop, camera feed,
microphone, packet body or text typed by a player.

## Before testing

* Use a dedicated test login and an already approved, provisioned SSH alias
  from the client to the Linux test host. Check the expected host key through
  the usual trusted channel. Leave SSH, firewall, routes, radios, display
  settings and running services alone. Skip unavailable network conditions.
* On the host prepare the existing [VM prerequisites](../../clients/native/VM-TRIALS.md)
  offline in an isolated tree with the exact worker revision pinned in
  `tools/stage.py`. Use only disposable game templates. Never point the
  kit at a live library, a desktop or a player's VM.
* On both machines run `uv sync --frozen` with Python 3.12 or 3.13. For the
  client, install the project Playwright Chromium build in the test account
  (`.venv/bin/playwright install chromium`) or set `VIRTAX_TEST_CHROMIUM` to
  the absolute path of a trusted build with the requested decoder. Keep the
  browser sandbox enabled. Use a full Chromium build for a real display.
  The field client rejects headless Chromium even if its virtual screen
  advertises fullscreen. Keep the window focused for the timed block.
  Both viewers fill the primary display. Input starts once the window has
  held focus there for a second. A `focus` or `screen` status means it
  never did, so repeat the pair.
* The client needs a C compiler, pkg-config, SDL2 (at least 2.0.18), Opus and
  FFmpeg development libraries with libavcodec, libavutil, libswscale and
  dav1d. For the Mac use the hardware and FFmpeg build that supports the
  chosen VideoToolbox decoder. The field build uses a dynamic library on
  macOS. Run the following on the client, from the repository root.

```sh
make -f tools/field/Makefile
.venv/bin/python -m tools.field --inventory
```

Record the numeric device label with the same physical screen, power source
and display mode for every pair. Inventory lists display capabilities and,
on macOS, VideoToolbox codec support. A null refresh may indicate variable
refresh. The SDL mode and Chromium animation rate are diagnostic only. Use
the actual refresh measured during each take for screen comparisons.

## Exercise the harness offline

A Linux development host with FFmpeg's libaom-av1 and libx264, the field
build and a sandboxed test browser can exercise both clients without any
VM, GPU, external service or SSH connection. These commands make new files.
Restart failed attempts in separate files and keep the originals.

```sh
mkdir -p .build/results
.venv/bin/python -m tools.field --dry-run --game range --fps 60 --seconds 4 \
  --pairs 2 --hits 3 --out .build/results/range-card.jsonl
.venv/bin/python -m tools.field --dry-run --game slipstream --fps 120 --seconds 4 \
  --pairs 2 --out .build/results/flight-card.jsonl
```

The simulation acknowledges a control before it changes the card. It waits
50 ms before each response. A result faster than the injected hold, an
unconfirmed Space transition or a response on the wrong video frame fails
the run. This checks the measurement path, including the difference between
acknowledging an input and seeing its effect. Card bitrate, content,
hardware and sound do not model a game.

## Private route

Create a private, executable `.build/field-host` file in the prepared host
checkout. Substitute the local absolute paths in this example. Keep the
actual paths, alias, SSH configuration and any access material out of Git
and shared output. The lock must be the existing shared test lock.

```sh
#!/bin/sh
set -eu
umask 077
export VIRTAX_SRC=/absolute/path/to/matching/worker
export VIRTAX_MESA="$VIRTAX_SRC/worker/gpu/.build/mesa"
exec .venv/bin/python -m tools.field.host --lock /absolute/path/to/existing/single.lock --wait 180
```

Set permissions to 0700. Never run the host directly or wrap it in another
lock. A real turn acquires the existing exclusive lock once, checks game
reservations and load there, monitors for other sessions and releases its
own player service before unlocking. A busy host can decline a turn. The
client yields between turns. A failed start, timeout or lost connection
does not authorize terminating any other service.

On the **client**, set `VIRTAX_FIELD_SSH` to the existing SSH alias and
`VIRTAX_FIELD_ROOT` to the host checkout's absolute path without spaces.
The client uses a new OpenSSH master, disables inherited forwards and agent
and X11 forwarding, requires an enrolled host key, and forwards the same
ephemeral IPv4 loopback port at each end. It checks a per-run nonce before
sending the disposable token to the forwarded port. A port conflict fails
the turn. Only the built-in test title is granted to a new temporary
invited identity. This path omits provider login, public ingress and TLS
termination. SSH encryption and buffering are part of the measured link.

For a first Mac test, use H.264 on the synthetic card if supported.
`--test-card` uses the real client display and private route with no VM.

```sh
mkdir -p .build/results
.venv/bin/python -m tools.field --remote --test-card --device 1 --network ethernet \
  --game range --codec h264 --fps 60 --pairs 1 --hits 3 --out .build/results/route.jsonl
```

Choose only a label that describes the actual route. A tunnel over a LAN
does not count as an internet test. Verify the access medium at the client,
and for an overlay also verify whether the route is direct or relayed.
Record only coarse facts. Never include addresses or SSIDs.

## Matched play

For each available route (`ethernet`, `wifi-good`, `wifi-weak`, `internet`),
start with Range and Slipstream at 1080p60 and then 1080p120. Hold the seat,
display, power, scene, codec and application builds fixed. For good and weak
Wi-Fi use existing locations with sustained strong and weak reception
respectively. Record how that distinction was verified. Do not simulate
these labels by changing host networking. The following is one example
block on a verified wired connection.

```sh
.venv/bin/python -m tools.field --remote --device 1 --network ethernet \
  --game range --fps 60 --codec av1 --pairs 2 --seconds 30 --hits 6 \
  --out .build/results/range-60-a.jsonl
.venv/bin/python -m tools.field --remote --device 1 --network ethernet \
  --game slipstream --fps 120 --codec av1 --pairs 2 --seconds 30 \
  --out .build/results/flight-120-a.jsonl
```

Each pair is a fresh session per viewer. Odd pairs start native, even pairs
start Chromium. Use at least four complete crossover blocks per condition
for exploratory intervals. Retain all failures and repeat the whole block.
Also collect sustained runs with `--seconds 300` when the shared host has
headroom. Keep hands off the game during scripted play. An opening Space
press and release and a further second warm the decoder. The same sequence
of timed presses and releases then exercises a new game in both viewers.
There is at most one unconfirmed input. Range hits run separately afterwards.
Slipstream has no comparable score sound.

The target is balanced 8-bit AV1, 18 Mb/s at 60 and 30 Mb/s at 120.
Use `--codec h264` for a separate matched 8-bit H.264 block on devices
without AV1 support. Some modes drop to 720p. A requested mode alone is
insufficient. Inspect actual decoded output, renderer, decoder and stream
changes. A software or unidentified decoder belongs in a separate group.
Never report an unmatched, interrupted or changed session as a win.
Use `--local-vm --lock "$TRIAL_LOCK" --wait 180` instead of the remote,
device and network arguments for a **software control on the host**.

## Split the host delay

`host` is usually the longest part of a response. Add `--stages` to a real
VM run, local or remote, to divide it. Run these as their own blocks. Never
pool them with ordinary sessions, because tracing adds work on the host.

```sh
.venv/bin/python -m tools.field --local-vm --lock "$TRIAL_LOCK" --wait 180 \
  --game slipstream --pairs 2 --seconds 20 --stages --out .build/results/flight-stages.jsonl
```

The kit starts a traced copy of the game service in the same private unit.
It reads FFmpeg's own frame counters, which contain a number and a size and
no pixels. Each counter must match the index and byte count of the packet
that reached the viewer. AV1 may differ by up to 8 bytes, because the muxer
drops a delimiter that FFmpeg has already counted. A wrong size or order
discards every encoder time in the session. A session with none left has the
status `untraced`.

* `to_encoder` runs from the input's arrival to the picture's entry into the
  encoder. It includes the input tunnel, the game, its frame schedule,
  capture and the copy to FFmpeg. In Slipstream `guest_to_scanout` ends when
  the matching monitor picture and game state are both available, and
  `scanout_to_encoder` is the rest.
* `encode_to_packet` runs from there to the parsed packet. Where the
  completion notice arrived in order, `encode` and `mux_to_parser` divide it.
  These two cover a subset of the frames. Check their `n` and
  `encoder_split` before comparing them with the other rows.
* `send_queue` runs from the parsed packet to the WebSocket send. It
  includes waiting for the viewer to confirm earlier frames.

Percentiles of separate stages do not add up. Use the `events` rows, where
`to_encoder + encode_to_packet + send_queue = host`. Range also draws its
frame counter in these runs, which makes its distinct rate measurable.

## Report the results

```sh
.venv/bin/python -m tools.field.report .build/results/flight-stages*.jsonl
```

Add `--json` for every aggregate and the count of failed, refused and
incomplete sessions. The report contains no events or clock times. It keeps
conditions and traced runs apart, and refuses to pool different builds or
decoders. Intervals come from resampling whole pairs, because inputs within
one session are not independent. Fewer than four complete pairs give no
interval. With four to ten pairs treat the interval as a rough guide.

The second table divides the mean response into stages, for all responses
and for the slowest twentieth. It shows where the worst delays accumulate.

## First macOS client

An M4 Max laptop with its lid closed, on mains power, drew on its primary
external 1080p 60 Hz monitor on 2 January 2027. The route was an SSH tunnel
over a wired LAN with a 100 Mbit/s adapter. App `76967fb`, worker `6610f78`,
1080p60 8-bit AV1 at about 17.5 Mbit/s, VideoToolbox decoding in both viewers,
Chromium 161. Each game has four pairs of 30-second sessions in alternating
order. All 16 sessions completed with no freeze, missing picture or missed
sound. Times are in milliseconds from the generated press to the end of the
viewer's draw call. **They exclude the compositor and the monitor.**

| Game | Native p50 / p95 | Chromium p50 / p95 | Native minus Chromium p50 | Native minus Chromium p95 |
| --- | ---: | ---: | ---: | ---: |
| Range | 30.7 / 41.5 | 30.6 / 37.8 | 0.1 (-2.1 to 1.9) | 3.7 (-1.6 to 7.2) |
| Slipstream | 29.9 / 35.0 | 24.6 / 33.8 | 5.3 (4.7 to 6.1) | 1.2 (-0.2 to 1.8) |

The ranges resample whole pairs. Four pairs make them a rough guide. Neither
p95 difference is clear of zero or reaches half a frame (8.3 ms). On this
client and route Chromium drew the typical Slipstream response about 5 ms
sooner. That reverses the order in the GB10 software control.

| Median stage | Native | Chromium |
| --- | ---: | ---: |
| Host, including game, capture and encoding | 17 | 17 to 23 |
| Picture sent to picture received | 4.0 | 4.3 |
| Picture received to drawn | 8.0 to 8.1 | 1.8 to 2.5 |
| of which decoding | 4.3 to 4.8 | 1.6 to 2.3 |
| of which upload | 2.7 to 2.9 | not reported |

The host remains the largest stage. In the viewer, native spends longer on
decoding and on copying the decoded picture back to the GPU. Chromium's canvas
call can return before the GPU has finished, so part of the 6 ms difference may
be work its endpoint does not see. Only a screen measurement can settle that.
At this bitrate a picture takes about 3 ms to cross a 100 Mbit/s link, which
accounts for most of the network stage.

Not covered: 120 fps, H.264, Wi-Fi, the internet, sustained play, battery use
and physical latency. An earlier round on app `0151962` lost one native session
to missing keyboard focus and had one pair on mismatched monitors. It is not
pooled here. On this desktop, which runs a tiling window manager, a native
window launched over SSH took focus in 0 of 12 starts until the kit asked a
second time, and in 6 of 6 after that.

## GB10 software control

These runs used the GB10 as both host and client on 1 January 2027: app
`a13fa11`, worker `6610f78`, 1080p 8-bit AV1, software decoding, drawing
without a display, over loopback. Each condition has six pairs of 20-second
sessions in alternating order. All 96 planned sessions completed. Response
runs from the generated Space press to the end of the draw that shows it.
**It excludes the screen and a real network. It does not predict another
device.**

| Ordinary runs | fps | Native p50 / p95 | Chromium p50 / p95 | Native p95 gain (95% interval) |
| --- | ---: | ---: | ---: | ---: |
| Range | 60 | 22.7 / 33.9 | 30.4 / 34.4 | 0.5 (0.1 to 2.0) |
| Range | 120 | 15.4 / 18.1 | 22.9 / 26.9 | 8.8 (8.8 to 9.3) |
| Slipstream | 60 | 23.4 / 32.4 | 29.7 / 34.2 | 1.8 (0.8 to 2.4) |
| Slipstream | 120 | 16.3 / 22.6 | 26.3 / 33.1 | 10.5 (9.7 to 12.0) |

Half a frame is 8.3 ms at 60 fps and 4.2 ms at 120 fps. Native passed that
mark at 120 fps in both games and at 60 fps in neither. The only freeze was
one 92 ms gap in Chromium's Slipstream at 120 fps.

Separate traced runs show the mean time in each stage, in milliseconds.

| Viewer, slowest 5% of responses | fps | Before the encoder | Encode | Send and network | Viewer |
| --- | ---: | ---: | ---: | ---: | ---: |
| Range, native | 60 | 27.8 | 2.3 | 0.6 | 3.7 |
| Range, chromium | 60 | 23.1 | 2.4 | 0.9 | 9.3 |
| Range, native | 120 | 13.3 | 2.2 | 1.4 | 3.6 |
| Range, chromium | 120 | 11.2 | 2.1 | 5.3 | 10.5 |
| Slipstream, native | 60 | 24.6 | 2.3 | 0.6 | 5.7 |
| Slipstream, chromium | 60 | 21.4 | 2.3 | 1.1 | 10.2 |
| Slipstream, native | 120 | 15.2 | 2.2 | 1.8 | 5.4 |
| Slipstream, chromium | 120 | 13.8 | 2.1 | 5.8 | 13.4 |

The largest delay is the wait before the picture reaches the encoder: the
input tunnel, the game's next frame, and capture. It exceeds the whole viewer
in every row, and encoding takes about 2 ms in all of them. Changing the codec
or the encoder preset cannot remove it. Going from 60 to 120 fps
shortened it by 8 to 15 ms. At 120 fps Chromium's own decode and draw is
the next largest part.

### Fewer captures ahead does not help

The server asks Range for two captures ahead of the encoder. A test-only
build asked for one, to see whether waiting captures made responses late. The
rule, set first, was a p95 gain of half a frame with no loss of pacing. It
failed in all four conditions. Each has eight pairs, 736 inputs per setting,
app `f7f2df3` and the same host limits as above.

| Viewer | fps | Two ahead p95 | One ahead p95 | Gain from one (95% interval) |
| --- | ---: | ---: | ---: | ---: |
| Native | 60 | 33.3 | 33.9 | -0.6 (-2.2 to 1.1) |
| Native | 120 | 18.4 | 18.5 | -0.1 (-0.6 to 0.6) |
| Chromium | 60 | 34.7 | 34.5 | 0.2 (-0.4 to 0.7) |
| Chromium | 120 | 28.2 | 30.1 | -1.9 (-3.6 to -0.3) |

Times are in milliseconds. Distinct frames stayed at 59.9 or more and 119.9 or
more per second. One ahead had three freezes at 60 fps and two ahead had none, too few
to compare. The busy host refused four turns, which were repeated. Receipts
were not the cause either: at most 0.35% of pictures waited over 2 ms between
the encoder and the send. Keep two captures. The code is on branch
`wezn/field-credits-8b9a`, not in the product or the kit.

## Reading the records

The output is private, append-only JSON Lines. It starts with inventory and
the planned session count. A numbered job is flushed before each start. A
result row follows when possible. Count absent, refused, interrupted,
unmatched, failed and successful sessions separately. A crash can leave an
unanswered job. Only sanitized numeric measurements and known categories
belong in a published report.

* The software endpoint is generated Space dispatch to completed draw.
  For Range the observer checks the decoded lamp. For Slipstream it matches
  the boost state and acknowledged control sequence on the drawn frame.
  Native present return and browser callbacks are separate from scanout.
* Each event joins the host input, the outgoing stream generation and
  packet ID, client receipt and draw. `up` and `down` include application
  scheduling, SSH and the network. `host` includes the guest, capture,
  encoder and sender. Never assign that entire duration to one stage.
  Browser decode includes scheduling to the draw callback. Native decode
  and transfer timings are separate library calls.
* Four timestamps per clock exchange bound host minus client time. Intersect
  the possible offsets, allowing 0.2 ms timestamp error and 200 ppm relative
  drift. The midpoint is an estimate. Report each one-way value with its
  bound. Reject unbracketed, inconsistent or reordered timing. The complete
  input-to-draw measurement uses only the client clock.
* Percentiles use nearest ranks. Draw rate counts completions in the window.
  A long gap exceeds 1.5 nominal frames. A freeze spans at least 50 ms and
  three periods. Frozen time excludes one expected period. Count partial
  gaps at both ends. Distinct rate requires a readable guest counter across
  the window. A missing counter is unknown. Slipstream's HUD time is a
  proxy for game progress. Packet sequence alone cannot establish motion.
* Video Mb/s covers encoded payload received, excluding audio, protocol
  headers, encryption and retransmission. Count received pictures without
  a draw separately from packets missing between observed stream IDs.
  CPU uses process time divided by wall time in cores. Missing process or
  battery readings remain unknown. A short battery sample cannot establish
  energy efficiency.
* The sound check compares the first audible PCM sample's scheduled time
  with the drawn score in Range. Positive means sound was scheduled later.
  Native checks the mixed samples at SDL enqueue, including any leading
  silence. Allow one 256-sample callback (5.33 ms at 48 kHz) for queue
  granularity. Chromium uses the Web Audio start time and playback rate.
  Speaker output, panel scanout and physical input delay require an external
  measurement. Never infer them from software timings.

Keep raw media off the host. For a screen study frame only the dedicated
game display and an electrically coupled trigger indicator together, or use
one sensor clock for both signals. Measure the display cadence independently
during the take. Report sample period, exposure, trigger skew and scan
position. Require a repeatable p95 gain of at least `500 / measured_hz` ms
after uncertainty, with matched picture quality, frame pacing and audio.
Scope conclusions to the actual device and network.
