# Measuring a host desktop stream

The launcher can capture a game desktop at more than 1080p. A video setting
alone cannot show whether the game drew that many pixels or whether consecutive
pictures are different. The [desktop probe](../../tools/launcher/desktop_probe/measure.py)
checks the stages separately. The [HDR experiment](HDR-PROBE.md)
tests synthetic 10-bit PQ pixels independently of this SDR capture.

## Check the stream while playing

Open the performance panel. The mode line shows the decoded picture
height. The next line compares the decoded dimensions with the video
area in the viewport, including the browser's device pixel ratio. For
example, a 1080p frame filling a 3840 × 2160 viewport is **upscaled**,
even if the backing canvas itself has 2160 rows. The optional pinned
statistics keep the upscaling label visible in fullscreen.

A pixel match describes that viewport alone. A game can render at a
lower internal resolution, and browser zoom, OS scaling and the display
can all affect the final picture. The browser cannot verify panel pixels
or scanout. Resizing the viewer leaves the game's coordinates unchanged.

## Repeat the controls

Use an otherwise idle, single-GPU Ubuntu ARM64 GB10 host with FFmpeg NVENC,
Xvfb, XTest, XFixes, a C compiler and the development headers for EGL,
OpenGL, X11 and Xext. Install the locked Python environment and Playwright
Chromium headless shell. Set `VIRTAX_SRC` to the matching worker checkout.
Set `LOCK` to the existing coordination file used by all GPU and VM trials
on this host. Never recreate or externally lock that file for this command.

```bash
uv sync --frozen
.venv/bin/python -m playwright install chromium --only-shell
out=$(mktemp -d)
probe() {
    .venv/bin/python -m tools.launcher.desktop_probe.measure \
        --lock "$LOCK" --wait 600 --seconds 15 --out "$out/$1.json" \
        --height "$2" --fps "$3"
}
probe 1080p120 1080 120
probe 1440p60 1440 60
probe 2160p30 2160 30
```

Each invocation acquires the existing file once. It checks for active games
and host load after acquisition, samples resource pressure during play,
and releases the lock after cleanup. Exit 75 means the host was busy.
Let other waiting trials run before repeating. Output paths must be fresh.

The fixture uses a temporary library, a private Xvfb with an automatically
assigned display number and a random cookie, a private Unix socket, and
one authenticated loopback viewer. A native NVIDIA EGL program uses the
project's [canyon shader](../slipstream/flight.frag) with a moving camera,
particles, a dark ramp, text and 1-pixel lines. This is a synthetic host
application. It does not boot Slipstream or access a player's desktop.
The audio marker is generated in memory. Desktop systemd startup, game
installation, login, microphone, PulseAudio and physical devices are outside
this measurement.

## Reading the report

- **Source.** The renderer checks the GL viewport and 8-bit RGB channels,
  then submits the native image with MIT-SHM. Each completed render carries
  a new 16-bit serial and the current X11 Space key state. The source aims
  for 150 Hz on a 120 fps stream and 90 Hz otherwise. Use `--render-fps` to
  vary the source independently. A fast game can draw intermediate pictures
  between capture ticks.
- **Capture and encode.** The desktop checks the X dimensions. The report
  records x11grab's requested size, counts compressed frames read from
  FFmpeg and video messages at the Unix bridge independently and
  inspects each encoder's first actual keyframe with ffprobe. Video
  Mbps counts received compressed payload bytes in the timed interval,
  excluding the five-byte message header. Audio counts its own messages.
  Neither includes TCP, TLS or WebSocket overhead. The early controls
  below counted packets at the bridge only, before separate counters
  for the encoder and bridge were added.
- **Decode and display.** The report records WebCodecs configuration,
  coded, visible and display dimensions, plane format and color description.
  The report also gives Chromium's acceleration status. The player uses
  its normal canvas. The test reads a two-row strip from
  each decoded frame to recover its serial. A draw with an unchanged serial
  is a repeat. `missed_slots` counts the shortfall from the negotiated
  target (30 for injected CPU fallback). `requested_slots_lost` uses the
  requested rate even when it was unavailable. Check `scaled_draws`,
  `modes`, `streams` and `bitstreams` before claiming a target was met.
  A reduction can occur during startup before timed measurements begin.
  Skipped renders count source pictures between captured serials. They
  include deliberate sampling of a faster source.
- **Decoder timing.** `decoded_fps` counts WebCodecs output callbacks
  separately from canvas draws. For a drawn frame, `packet_to_output_ms`
  spans the browser message and decoder callback, `output_to_canvas_ms`
  ends at the start of `drawImage`, and `canvas_ms` covers the call itself.
  Their per-frame sum is the packet-to-draw time. Separate percentiles
  cannot be added. A picture can cross a measurement boundary, or be
  discarded at a stream change before drawing. Reports from earlier
  probes lack this breakdown.
- **Timing.** Input runs from synthetic key dispatch through the real
  launcher, XTest, game sampling, rendering, capture, encoding, loopback and
  decode to the first canvas draw with the matching key state. The browser
  alternates presses and releases with varying spacing. The report flags an
  outstanding input at the end. Gap statistics use consecutive draws or
  consecutive changed serials. The median and nearest-rank p95/p99 use the
  browser clock. Only render-to-draw and host sampling use the separately
  aligned monotonic clock. Check `worst_input_ms` and
  `worst_render_to_draw_ms` alongside `worst_fresh_gap`. A queue can
  keep producing distinct pictures long after those pictures were drawn
  by the game. A short gap alone can hide a long wait for an input.
- **Presentation.** The fullscreen test emulates a matching screen at DPR 1.
  CSS pixels multiplied by device pixel ratio give the intended output
  size. Canvas backing size and the latest draws sampled by animation
  callbacks are reported separately. A canvas draw can be superseded
  before refresh. `native_distinct_fps` counts different source serials
  drawn at the requested resolution. `raf_native_distinct_fps` counts
  only those sampled by an animation callback. Compare the latter with
  the requested rate on a client with enough refresh cycles.
  `raf_input_ms` times key changes through the first callback to sample
  the changed picture. A press overwritten by a release before any
  callback counts as an unsampled input. Check `raf_unsampled_inputs`
  alongside the percentiles and `raf_fresh_gap_ms` for gaps between new
  samples. Headless Chromium cannot establish scanout rate, physical
  scaling, panel quality or input-to-photon latency.
- **Sound.** A change in the synthetic PCM level marks a host key change.
  The signed offset is the scheduled Web Audio change minus the matching
  picture draw. A positive number means audio later. Between successive key
  events the probe requires a single scheduled transition in the correct
  direction. Check `unmatched_sound_intervals` for missing or ambiguous
  changes after a hold. The final event has no following interval.
  `sound_gaps_ms` counts total unscheduled time between adjacent buffers
  and `worst_sound_gap_ms` is the longest interruption. These measurements
  exclude speakers and display latency.
- **Cost.** Samples report mean whole-host CPU, GPU, encoder, decoder and,
  where available, power during the measurement. These include Chromium and
  any other host work. GPU busy and encoder busy are independent counters.

For a GB10 with the NVIDIA Vulkan ICD in `/usr/share/vulkan/icd.d`,
`--vulkan` asks Chromium to use an accelerated ANGLE canvas and checks
that it reports one. The default headless shell disables accelerated
compositing even when WebGL identifies an NVIDIA device. The
`video_decode` feature flag alone cannot establish hardware decoding.
Check the decoder properties, if available, and video engine counters.

Use `--codec av1` to simulate a browser lacking 10-bit AV1 or `--codec h264`
to simulate no AV1. The selected decoder still processes real video.
`--cpu` injects two NVENC startup failures and exercises libx264. Use
`--exercise` for pointer mapping, resize, fullscreen HUD and reconnect
checks. `--dip 12` simulates a link at 160 Mbps with 10 ms one-way delay
dropping to 12 Mbps for four seconds, followed by manual restoration.
For contention, build [the CUDA load](../../tools/windows/gpu_load.cu)
as in [the VM tests](VM-GAMES.md#measure-gpu-contention) and supply its
path with `--load`. It runs the 5,000-iteration, six-kernel batch.

## First controls on the GB10

Measured on the launcher at `fe26f5c` with Chromium headless shell
161.0.8219.4, single viewer, balanced tier, 15 seconds per run.
Each row uses a separate disposable desktop. Motion, text and particles
are generated. These are loopback measurements with the probe enabled.

| Requested | Source renders/s | Forwarded/s | Draws/s | Distinct/s | Repeats | Missed slots | Video Mbps | Animation samples/s |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1080p120 | 150.02 | 120.03 | 120.03 | 119.97 | 1 | 1 | 29.95 | 59.98 |
| 1440p60 | 90.03 | 59.97 | 59.97 | 59.97 | 0 | 0 | 32.39 | 59.84 |
| 2160p30 | 90.04 | 30.03 | 29.97 | 29.97 | 0 | 0 | 36.39 | 29.83 |

All three reported the requested dimensions at the GL viewport, X desktop,
capture, AV1 keyframe, decoded visible rectangle, canvas backing and
emulated fullscreen viewport. The 8-bit source was encoded to 10-bit
limited-range 4:2:0 AV1 Main, decoded as I420P10, with BT.709 primaries,
sRGB transfer and a BT.470BG matrix. This is SDR. No physical monitor was
measured. In particular, the headless animation loop observed only about
half the 1080p120 draws.

| Mode | Key changes | Input to draw ms | Changed picture gap ms | Longest gap ms | Render to draw ms | Packet to draw ms |
| --- | ---: | --- | --- | ---: | --- | --- |
| 1080p120 | 111 | 25.4 / 31.2 / 36.7 | 8.7 / 10.9 / 11.9 | 15.3 | 18.3 / 23.0 / 24.3 | 8.9 / 13.2 / 14.6 |
| 1440p60 | 110 | 41.6 / 51.2 / 52.3 | 16.5 / 20.4 / 22.7 | 24.7 | 25.8 / 32.2 / 37.5 | 14.3 / 17.0 / 18.5 |
| 2160p30 | 108 | 85.6 / 104.2 / 108.9 | 33.6 / 39.3 / 40.2 | 42.5 | 54.8 / 68.6 / 73.1 | 30.8 / 36.7 / 43.9 |

Triples give p50 / p95 / p99. Each run used one socket, with no mode
changes or outstanding keys. PCM averaged 1.54 Mbps with zero scheduled
gaps. The median scheduled sound change followed the draw by 12.6, 13.7
and 8.3 ms respectively. The near-end packet and draw counts can differ
by one as the measurement window closes with frames in flight.

| Mode | Host CPU % | GPU % | NVENC % | NVDEC % | Reported W |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1080p120 | 31.1 | 26.5 | 18.2 | 0 | 24.1 |
| 1440p60 | 33.9 | 24.9 | 17.0 | 0 | 22.7 |
| 2160p30 | 34.4 | 53.1 | 19.3 | 0 | 38.1 |

Resource numbers are means, including the synthetic renderer, capture,
launcher and headless client on the same machine. A hardware-decoding
client and an actual network can give very different results. Use repeated
matched runs to estimate a change of a few milliseconds.

## Match originals to the captured video

Use the same environment and lock as above. Leave 9 GiB of temporary
space for 240 packed RGB pictures at 4K. The capture and encoder use
the system FFmpeg and ffprobe. For scoring, set `VMAF_FFMPEG` to the
absolute path of an FFmpeg build with libvmaf, the v0.6.1 NEG model,
PSNR and float SSIM. The runs below used FFmpeg 6.1.1 for NVENC and
9.0.1 for scoring. Scoring runs on the CPU after GPU teardown.

```bash
.venv/bin/python -m tools.launcher.desktop_probe.measure \
    --lock "$LOCK" --wait 600 --vulkan --height 1440 --fps 60 --seconds 24 \
    --out "$out/live.json" --clip "$out/live.ivf"

score_desktop() {
    name=$1
    shift
    .venv/bin/python -m tools.launcher.desktop_probe.compare \
        --lock "$LOCK" --wait 600 --scorer "$VMAF_FFMPEG" \
        --out "$out/$name" --height 1440 --fps 60 --mbps 32 "$@"
}
score_desktop captured --clip "$out/live.ivf"
score_desktop native
score_desktop smaller --upscale
score_desktop storm --tempest
```

The optional clip contains up to 240 compressed pictures from the start
of this private test, including startup before the timed interval. Keep
the same-stem report with it. The comparison checks the clip digest,
encoder format, scene fingerprint, serials and key state where the
browser samples overlap. It rejects mode changes and reconnects. It
then draws the recorded sequence again with the same shader, HUD, time
base and key states. Repeated pictures retain their original weight.
This comparison uses decoded video before the browser scales it. Use the
same driver and renderer for both steps.

Without `--clip`, the comparison encodes a controlled sequence of 120
consecutive renders with the launcher encoder settings. Use `--frames`
to change the length, `--tempest` to add rain and lightning, or
`--codec av1` or `--codec h264` to measure 8-bit output. Pass the same
options to both sides of a comparison. The `--upscale` control filters
the original down to 1080p before encoding and enlarges the decoded
picture with Lanczos. This simulates lost resolution. It does not measure
a game rendering its UI at a different size.

Each output directory contains per-frame scores in `metrics.json`,
one-to-one crops from the lowest NEG frame in `worst.png` and the lowest
luma PSNR frame after the opening picture in `motion.png`. The sheets
pair text, gradients, motion, particles and cockpit shadows. The scoring
reference uses limited-range 10-bit 4:2:0 with the stream's matrix. The
crop metrics instead use the original RGB render and the decoded RGB
image. Text and ramp errors are RMS differences in 8-bit luma codes.
Line contrast is the difference between average bright and dark columns
relative to the source on an alternating one-pixel pattern. Ringing can
take this above 100%. Both sheets include luma RMS errors for the terrain,
particles and cockpit shadows. Compare the same frame numbers when
ranking local detail. A high full-frame score can hide unreadable text.

### GB10 comparison on the balanced tier

The live clips came from the desktop capture path with the encoder
startup fix in `fc5b940`. Each contained 240 different serials. The
other rows use the controlled 120-frame sequence. All used 10-bit AV1
from 8-bit SDR renders. Mbps uses received video bytes over 24 s for
the live runs and packet bytes at nominal fps for the controlled runs.
Scores are useful for ranking these particular synthetic clips.

| Source and output | Mbps | Mean NEG | Worst NEG | Mean Y PSNR dB | Mean SSIM | Worst-frame text error | Line contrast |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Live 1440p60 | 32.35 | 99.98 | 94.42 | 50.61 | 0.9993 | 2.50 | 100.16% |
| Live 2160p30 | 36.38 | 99.98 | 95.10 | 52.72 | 0.9996 | 2.50 | 99.84% |
| Native 1440p60 | 32.60 | 99.96 | 94.76 | 51.09 | 0.9994 | 2.42 | 99.65% |
| 1080p60 upscaled to 1440p | 32.86 | 94.09 | 85.70 | 34.38 | 0.9993 | 15.54 | 0.24% |
| Native 1440p60 in the storm | 32.23 | 99.75 | 94.00 | 50.26 | 0.9990 | 2.07 | 99.79% |

The opening picture had the lowest NEG in each case. In the matched
native and enlarged runs the worst subsequent luma PSNR was 49.69 and
34.13 dB respectively. Both targeted 32 Mbps. Even a similar average
SSIM here can hide the loss of the one-pixel lines.

## Simulate a client and link

- `--display-height 2160 --dpr 2` gives a 1920 × 1080 CSS viewport on
  an emulated 3840 × 2160 screen, independently of the requested video.
  Use `--exercise` to repeat the pointer check after resize and reconnect.
- `--simulate-hz 120` requests compositor ticks from Chromium at 120 Hz.
  Slow ticks are skipped. Compare actual callbacks (`raf_callbacks_fps`),
  latest unique draws at those callbacks (`raf_distinct_fps`) and total
  unique draws (`distinct_fps`). All three can differ. These are browser
  simulations and cannot verify which pictures reached a physical panel.
- `--link-mbps 100 --delay-ms 20` tests a rate-limited loopback connection
  with 20 ms of delay each way. Add `--dip 12 --auto-restore --seconds 24`
  to measure automatic recovery. Inspect `drop_at`, `recover_at` and
  `modes` for timing in browser milliseconds. `--dip` also checks the
  pointer while reduced. A deliberate reconnect with `--exercise` runs
  after the timed interval, so the report can have two streams even
  when only one socket was used during measurement.
- `--delay-bursts --seconds 19` pauses delivery in both directions on
  a simulated 160 Mbps link with a baseline delay of 10 ms each way.
  Three bursts add 160, 245 and 180 ms to the one-way delay. Each starts
  four seconds after the last one ends and lasts 50 ms longer than the
  extra delay. Check `delay_bursts`, `modes` and `streams` to distinguish
  a late group of receipts from a sustained drop in available bandwidth.
  Choose either this test or `--dip`.
- `--simulate-decode-ms 14 --seconds 18` queues full-size decoder outputs
  three seconds into a run. The player receives each one 14 ms after it
  arrived or after the previous delivery, whichever is later. Use 25 ms
  to put pressure on a 60 fps stream. The actual WebCodecs callback still
  ends `packet_to_output_ms`. The artificial delay is included in
  `output_to_canvas_ms`. `delayed_outputs` counts pictures queued during
  measurement. A mode change can discard some of them. Use at least six
  seconds without `--clip`. The simulation tests response to a backlog.
  It does not measure the speed of a different decoder.

### Two groups of delayed receipts

A desktop can stop receiving draw acknowledgements while there are
pictures going to the browser and receipts coming back. The first group
of receipts can arrive well before the second. At 60 fps or faster, the
host allows both groups to return within the existing 700 ms hold if
receipts had gone quiet for at least 105 ms. It sends no new pictures
during this wait. Three slow intervals, a mode change or the deadline
end the wait. A 30 fps desktop retains the earlier test because two
large frames can already take hundreds of milliseconds on a slow link.
The VM and standalone senders keep their previous rules.

In the GB10 loopback test above, Chromium drew 10-bit AV1 from the moving
scene using an accelerated canvas. Both rows used Balanced, `--vulkan`,
`--delay-bursts --seconds 19` and `--simulate-hz` equal to the stream rate.
Compare the longest interval between distinct pictures with the age of
the oldest picture drawn. Values are milliseconds.

| Desktop | Max gap before → after | Max age before → after | Worst completed key before → after |
| --- | ---: | ---: | ---: |
| 1080p120 | 1,218 → 274 | 369 → 536 | 734 → 436 |
| 1440p60 | 675 → 265 | 388 → 516 | 781 → 445 |

Both new runs kept one connection at native resolution. Before the
change, 1080p120 reconnected with a key change still outstanding and
1440p60 changed modes six times. Keeping the queue allowed some older
pictures to be drawn. Sound scheduling gaps still totalled 433 and
504 ms respectively. These are single runs of an injected disruption.

For the separate bandwidth test use `--vulkan --seconds 20 --auto-restore`
with `--dip 12` at 1080p120 or `--dip 6` and `--dip 4` at 1440p60.
All three trials reduced to 720p and recovered to native on the same
connection. Reduced pictures are upscaled. The worst completed key
took 383, 629 and 649 ms respectively. A bandwidth drop can still
interrupt play even when the sender recovers automatically.

## Check the first picture after changing streams

A warmed desktop encoder can hold pictures grabbed before it was paused.
A new packet timestamp alone cannot show how old the contents are. On
90 and 120 fps desktops, FFmpeg assigns times at the filter to retain the
requested bitrate. An old capture can acquire a new time there.

Use the same [probe setup](#repeat-the-controls) to start a 1080p renderer
at 150 Hz and repeatedly warm, pause and resume an AV1 encoder. Each pause
lasts 105 to 293 ms. The test decodes the first independent picture from
each resume and finds the render time by its visible serial. It fails if
the scene did not move during a pause or if a first picture predates that
pause. A picture rendered just before resume can be the newest one on
the desktop.

```bash
for fps in 90 120 60
do
    .venv/bin/python -m tools.launcher.desktop_probe.resume \
        --lock "$LOCK" --wait 600 --fps "$fps" --cycles 12
    sleep 6
done
.venv/bin/python -m tools.launcher.desktop_probe.resume \
    --lock "$LOCK" --wait 600 --fps 120 --cycles 12 --tempest
```

The high-rate input queue now holds one packet. After a gap the encoder
passes over the first three timestamped pictures before forcing the new
keyframe. A second gap restarts the count. At 30 and 60 fps the original
X11 timestamps are available, so the first picture after the gap still
starts the sequence. Ordinary play does not wait for a new keyframe.

On the GB10, comparing the same probe on main (2358854) and with this
change, the first picture had these ages relative to resume. Negative
times mean the source rendered before resume. The packet time measures
the wait for that first independent picture, before transport and decode.

| 1080p AV1 10-bit SDR | Predated pause | Render time range (ms) | Median packet time (ms) |
| --- | ---: | ---: | ---: |
| 90 fps before | 10/10 | −493.4 to −110.5 | 8.2 |
| 90 fps after | 0/12 | +9.1 to +26.5 | 22.1 |
| 120 fps before | 10/10 | −566.5 to −110.8 | 8.4 |
| 120 fps after | 0/12 | +4.5 to +13.5 | 15.8 |
| 120 fps after, heavier shader | 0/12 | −1.3 to +17.5 | 21.6 |
| 60 fps unchanged | 0/8 | −5.2 to −0.1 | 8.4 |

This trades some wait at a stream change for a fresh picture. During
40 seconds of uninterrupted 1080p120 with the accelerated browser canvas
(`--vulkan`), the probe counted 119.98 distinct pictures/s, 29.92 Mbps
of video and 24.1 ms p95 from synthetic key input to canvas draw.
The corresponding control measured 120.00, 29.91 and 24.3 ms.
The sample sizes above are observations on one FFmpeg build and host.
