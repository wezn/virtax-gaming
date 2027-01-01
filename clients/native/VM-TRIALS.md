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
is nonblocking. Add `--wait 120` to queue up to two minutes for each turn.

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
(720p) or `range` (1080p), `av1` or `h264`, and 60 or 120 fps. One round
runs native then Chromium. Subsequent rounds alternate order. Balanced
quality sets the same encoder target for both. Encoded bytes vary with
the evolving game. Each run checks the server selection, game and dimensions
and rejects mode changes, reconnects or a missing input response. The report
also checks for changes to the launcher, client, worker, game build, driver,
startup method or rendering path. Discard incomplete reports. A completed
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
