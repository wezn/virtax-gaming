# Comparing the viewers on disposable VMs

Use this optional test on a prepared GB10 with a private checkout. It creates
one library and one VM per viewer run and releases both before the next lock
request. It never accepts a player URL, uses a personal library or takes over a
game. The [software replay](MEASUREMENTS.md) is the portable comparison and
should run first.

## Prerequisites

- Follow the [native build](README.md#build-on-linux) and
  [sandboxed Chromium](README.md#try-it-without-a-gpu-or-real-account) steps.
  Use the same browser executable for replay and VM tests. The login check
  also needs `certutil`.
- Use a separate copy of the [prepared game host](../../examples/launcher/VM-GAMES.md).
  Set `VIRTAX_SRC` to a clean checkout of the worker revision in `tools/stage.py`.
  Set `VIRTAX_MESA` if its verified offline guest package is elsewhere. Build
  Slipstream and its monitor for this checkout. For Range use the same
  runtime, VMM and disk preparation for both clients.
- Coordinate with other users of the machine. Set `TRIAL_LOCK` to the existing
  regular file used by everyone sharing the GPU. Do not create, replace,
  truncate or remove it. The tool opens it read-only, takes an exclusive
  flock, checks the inode, calls `vm_demo.check_idle()` and checks host
  load, memory, temperatures and video engines before starting. It stops
  its own trial if another game appears. Leave the process running through
  VM teardown even after interrupting it. A refusal means to retry later.

## Bounded runs

Use a fresh output pathname on every invocation. The default lock request
is nonblocking. Add `--wait 120` to allow two minutes per turn for the lock
and transient host load. If CPU, GPU or video engines are busy before
admission, the command releases the lock for at least five seconds, then
rejoins the queue with the remaining time. A successful row reports any
retries in `idle.load_retries`. A game or reservation, a failed safety
check such as thermal pressure, or a failure after admission ends the
comparison. No started trial is automatically repeated.

```sh
mkdir -p .build/native-results
.venv/bin/python -m clients.native.vm_benchmark --lock "$TRIAL_LOCK" \
  --login --game slipstream --codec av1 --samples 12 \
  --out .build/native-results/login.json

.venv/bin/python -m clients.native.vm_benchmark --lock "$TRIAL_LOCK" \
  --game range --codec h264 --fps 60 --samples 96 --rounds 4 \
  --out .build/native-results/range-h264-60.json
```

The first command creates a throwaway test issuer, HTTPS library, CA,
invitation for just that game and temporary player. It verifies rejection
without trust, signs in twice via the real browser pages and hands the
temporary session to the native client over a pipe. The player selects a
new VM, checks the opening picture, presses and releases Space, verifies the
responses and signs out. This run exercises authentication and cold start.
Keep it separate from the comparison.

The second command uses the two ordinary owner clients against separate
fresh, preloaded copies of the same built-in game. Repeat for `slipstream`
or `range` (both 1080p), `av1-10`, `av1` or `h264`, and 60 or 120 fps. Above
60 fps the server sends H.264 at 720p. Each viewer is held to the chosen format.
Add `--gpu` to decode and draw on the GPU in both viewers. On a busy host prefer two reports
with `--rounds 2`. Each keeps a balanced order, and a lock timeout costs less. One round
runs native then Chromium. Subsequent rounds alternate order. Balanced
quality sets the same encoder target for both. Encoded bytes vary with
the evolving game. Each run checks the server selection, game and dimensions
and rejects mode changes, reconnects or a missing input response. The report
also checks for changes to the launcher, client, worker, game build, driver,
startup method (including a change between copied and privately mapped
checkpoint disks) or rendering path. Discard incomplete reports. A completed
report has `complete` set to true and `expected_runs` entries in `runs`.

## Measurement boundaries

Both processes run on the server over IPv4 loopback. No desktop, display
or sound device is needed. Use the same software draw endpoints, sampling
and resource accounting as in the [replay](MEASUREMENTS.md#method).
An extra opening press and release primes each VM. Each measured transition
begins just before dispatching Space through the viewer's input handler.
The test varies the pause before dispatch from 23 to 65 ms. It stops on
return from drawing the first responding frame. Slipstream pairs its boost
state with the scanout in the video header. Range lights a spot near the
top of the picture. Both probes inspect the corresponding decoded luma
sample. [Delayed simulated guests](MEASUREMENTS.md#check-the-input-clocks-without-a-vm)
test both endpoints including the case where input acknowledgement comes
before the responding picture.

Live missing counts cover gaps between the first and last drawn sequence
numbers inside each measured window. A guest may render frames that are
never encoded. Neither these counts nor the application queue can observe
those frames. A long gap exceeds 1.5 nominal periods. The timing run does
not measure hardware input, physical display latency or speaker output.
The two viewers get identical packets only in the separate replay.

## The whole desktop app

`app_trial` plays one disposable game through the real app instead of the bare
player. It pairs with a temporary library through the real sign-in pages, starts
the game, pauses, closes, opens again and resumes the same machine. It draws with
the GPU to an offscreen window.

```sh
.venv/bin/python -m clients.native.app_trial --lock "$TRIAL_LOCK" --wait 300 \
  --codec auto --fps 120 --seconds 10 --shots .build/native-results/app
```

It prints the time to the first picture, the picture rate and the chosen decoder
for both visits. `--shots` keeps three pictures of the run.

## Range hit sound

Add `--hits 12` to a Range trial. After the last timed Space response and
resource sample, each viewer resets the score, clicks the centered target,
checks the first cell of the score bar and watches for 250 ms after the hit.
The extra work is outside the response and frame interval distributions.
Whole-session audio packet counts include this pass. For a simulated test
with a deliberate delay before the score and the sound, use
[response_check](MEASUREMENTS.md#check-the-input-clocks-without-a-vm).

- `click_to_score_ms` ends at draw return for the first frame with a green
  level above 160 at (690, 75). A missing score fails the trial.
- `click_to_sound_ms` estimates the start of the first left-channel sample
  above 64/32768 in magnitude in the balanced PCM stream. The two viewers
  use the [same scheduling estimates as replay](MEASUREMENTS.md#synthetic-audio-timing)
  plus the sample offset within the block, allowing for Web Audio playback rate.
- `sound_minus_score_ms` subtracts the draw time from the estimated sound
  time for that hit. Positive values place sound later. Compare the sample
  counts with the score count. Unsounded hits yield no timing, and an
  entirely silent pass has no sound distribution.

This test relies on the built-in Range game being silent between shots.
Queued audio can drain, be reset or be dropped later. The SDL dummy device
and Web Audio clock do not tell us what would be audible at the speakers.

## Conversion of game pictures

Run a separate, untimed trial for each built-in game and codec.

```sh
.venv/bin/python -m clients.native.vm_colors --lock "$TRIAL_LOCK" \
  --game slipstream --codec av1
```

This starts a fresh VM at 60 fps, presses and releases Space, and keeps
only the first 60 consecutive compressed video payloads in memory, up to
32 MiB. It tears down the VM and releases the lock before replaying those
same payloads through both software clients. The test uses plain picture
headers for both games. Only aggregate errors and color metadata leave
the process.

The reference is FFmpeg's CPU decode of those payloads, with the signaled
limited-range YUV matrix applied to the corresponding 2×2 chroma sample.
The check requires explicit 8-bit 4:2:0 metadata and a supported matrix.
It uses the [replay RGB grid and error metrics](MEASUREMENTS.md#synthetic-fidelity).
Differences include chroma interpolation and rounding. This compares
conversion of decoded frames. It cannot recover encoder losses, evaluate
the original render or establish which output looks better on a monitor.
