# Experimental desktop viewer measurements

Use the browser as the default. The Linux client is faster here but remains an
experiment.

With both viewers drawing on the GPU, as the [desktop app](INSTALL.md) does, the
gap is small. In real 1080p120 games the app answered a key press 1.3–1.6 ms
sooner at the median and about 2 ms sooner at p95, used about a twentieth of the
browser's CPU time and under half its memory. It had no long gap in 16 runs,
counting those at 60 fps.
See [GPU drawing in both viewers](#gpu-drawing-in-both-viewers).

The rest of this page compares software decoding and drawing, which predates the
app and its 10-bit AV1.

| Question | Finding with software drawing |
| --- | --- |
| Latency | Native led in all 20 real VM pairs. Its median key press to drawn picture was 4.3–9.7 ms shorter per mode, about a quarter to just over half of a 60 fps frame. |
| Consistency | No clear difference in live play. Neither viewer missed a picture. Long gaps were rare in both and changed sides between series. |
| Fidelity | No visible difference expected. Both were within two levels of each other on real game pictures, and Chromium was slightly closer to the reference. |
| Resources | Native used about a fifth to two fifths of the CPU of a whole headless browser, and far less memory. |

Both viewers ran on the server. Most of the software gap is the time Chromium
spends drawing to its canvas without a GPU, and GPU drawing closes much of it.
Nothing here tells when a monitor showed a pixel or when a speaker made sound, and it
does not predict performance on another client.

### Should it be maintained?

Keep it optional and experimental, and keep the browser as the default. The
[desktop app](INSTALL.md) exists for players who want one. These numbers alone do
not justify it. Each change to the stream needs matching work here, as
with the color tags, smaller pictures and 10-bit AV1. It also needs its own
builds, drivers and sign-in support per platform. A few milliseconds measured
before the display do not pay for that. Against a GPU-drawn browser the gain is
about a quarter of a frame at p95. Look again if a separate client shows at
least half a frame, measured at the screen.

## GPU drawing in both viewers

Both viewers ran on the GB10 itself, one at a time, at 1080p and balanced quality
over IPv4 loopback. Chromium 159 kept its sandbox and drew its canvas with
NVIDIA's Vulkan driver. The run refuses a browser that fell back to CPU drawing.
Its video decoder stayed on the CPU, since the GPU's decoder counter read zero in
every Chromium run. The app decoded with
CUDA and drew with OpenGL into an offscreen window. So this compares what each
viewer can do here, not two equal decoders. A browser with hardware decoding on
another computer may use far less CPU.

Neither viewer waited for a display. The numbers stop when a draw returns, before
any window system, screen or speaker.

### Real VM games

Slipstream on app `fc5b940` with worker `6610f78`. Each row covers four fresh VMs
and 192 timed Space transitions in alternating order. Values are p50 / p95 / p99 in
milliseconds.

| Stream | Viewer | Response | Packet to draw | Draw interval | Long gaps | Peak queue | Cores | PSS MiB |
| --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: |
| 10-bit AV1, 120 fps | Native | 16.12 / 20.09 / 20.91 | 2.24 / 3.13 / 3.34 | 8.33 / 9.70 / 10.57 | 0 | 1 | 0.13 | 246 |
|  | Chromium | 17.70 / 22.30 / 25.10 | 4.10 / 5.10 / 5.60 | 8.40 / 10.40 / 11.30 | 3 | 2 | 2.50 | 686 |
| 8-bit AV1, 120 fps | Native | 16.13 / 19.49 / 20.74 | 1.95 / 2.83 / 3.07 | 8.34 / 9.70 / 10.33 | 0 | 1 | 0.10 | 242 |
|  | Chromium | 17.40 / 21.60 / 23.20 | 3.40 / 4.10 / 5.40 | 8.30 / 10.30 / 11.40 | 3 | 4 | 2.15 | 582 |
| 10-bit AV1, 60 fps | Native | 20.81 / 27.65 / 28.44 | 2.00 / 2.31 / 2.47 | 16.63 / 18.29 / 19.39 | 0 | 1 | 0.07 | 245 |
|  | Chromium | 23.20 / 31.20 / 32.80 | 4.80 / 5.90 / 6.20 | 16.60 / 18.80 / 19.60 | 0 | 1 | 1.42 | 589 |
| H.264, 60 fps | Native | 20.80 / 27.79 / 29.28 | 1.46 / 1.90 / 2.08 | 16.67 / 18.51 / 19.50 | 0 | 1 | 0.06 | 244 |
|  | Chromium | 24.10 / 32.70 / 35.00 | 5.40 / 7.00 / 7.30 | 16.70 / 18.60 / 19.60 | 0 | 2 | 0.84 | 519 |

No picture went missing in either viewer. A long gap is over 1.5 frame periods. The
queue is the number of pictures received but not yet drawn. GPU load and power
include the game and its encoder, so the reports keep them only as host counters.

### The same packets

The replay gives both viewers identical synthetic pictures for 6 seconds, four
times each in alternating order. "Done" waits for the GPU to finish the picture,
with `glFinish` in the app and a one-pixel read in the browser. That read costs
time of its own, about a millisecond, so compare the draw and done columns as a
range. The other columns come from separate runs without the wait.

| Stream | Viewer | Packet to draw | Packet to done | Long gaps | Peak queue | Cores | PSS MiB |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: |
| 10-bit AV1, 120 fps | Native | 1.98 / 2.37 / 2.62 | 2.13 / 2.53 / 2.74 | 0 | 1 | 0.14 | 281 |
|  | Chromium | 4.50 / 5.40 / 5.80 | 5.50 / 6.60 / 10.90 | 2 | 7 | 1.50 | 690 |
| 8-bit AV1, 120 fps | Native | 1.55 / 1.88 / 2.05 | 1.75 / 2.13 / 2.31 | 0 | 1 | 0.11 | 269 |
|  | Chromium | 3.50 / 4.30 / 4.70 | 4.60 / 5.50 / 9.90 | 5 | 21 | 1.20 | 594 |
| H.264, 120 fps | Native | 1.35 / 1.75 / 1.99 | 1.59 / 2.11 / 2.36 | 0 | 1 | 0.11 | 273 |
|  | Chromium | 1.60 / 2.20 / 2.40 | 2.80 / 3.70 / 11.50 | 6 | 29 | 0.72 | 598 |
| 10-bit AV1, 60 fps | Native | 2.01 / 2.35 / 2.63 |  | 0 | 1 | 0.08 | 280 |
|  | Chromium | 4.60 / 5.70 / 6.20 |  | 0 | 9 | 0.94 | 697 |
| 8-bit AV1, 60 fps | Native | 1.62 / 1.99 / 2.24 |  | 0 | 1 | 0.07 | 273 |
|  | Chromium | 3.80 / 4.60 / 5.10 |  | 0 | 10 | 0.79 | 607 |
| H.264, 60 fps | Native | 1.34 / 1.76 / 2.00 |  | 0 | 1 | 0.07 | 270 |
|  | Chromium | 2.10 / 2.40 / 2.70 |  | 0 | 4 | 0.54 | 577 |

No picture was missing. Chromium's larger queue peaks were rare. Its p95 stays
below one frame.

The app scheduled sound 6–8 ms after its picture at the median. Chromium's Web Audio
queue held 14–75 ms at the median, depending on the run. Both use dummy devices.

Both viewers draw within about one level of an uncompressed reference on average.
The reference repeats each color sample, and a perfect viewer that blends them
scores only 37.9 dB against it. So do not read the PSNR as a ranking. In 8-bit
AV1 and H.264 the two viewers never differ by more than one level. In 10-bit AV1 they
differ by 1.3 levels on average. There the app scores 35.3 dB and Chromium 40.5 dB,
which fits a browser that repeats color samples in 10-bit video and blends them in
8-bit. We did not look inside Chromium to confirm it.

### The whole app on a real VM

`app_trial` pairs the real app with a throwaway library, starts Slipstream, plays for
10 seconds, quits and comes back to the same VM. Each row is one run at 1080p. Left
to choose, the app took 10-bit AV1.

| Format | Visit | First picture | Pictures per second | Interval p50 / p95 / p99 |
| --- | --- | ---: | ---: | --- |
| 10-bit AV1, 120 fps | First, with a new VM | 4.73 s | 120.01 | 8.33 / 9.88 / 10.60 |
|  | Next, same VM | 0.35 s | 120.00 | 8.32 / 9.75 / 10.64 |
| 8-bit AV1, 120 fps | First | 4.72 s | 119.98 | 8.33 / 10.02 / 10.48 |
|  | Next | 0.34 s | 120.00 | 8.34 / 10.02 / 10.53 |
| H.264, 60 fps | First | 4.90 s | 59.99 | 16.70 / 18.25 / 19.08 |
|  | Next | 0.31 s | 60.00 | 16.71 / 18.53 / 19.19 |

Range was not played in the app.

### Repeat these runs

Set `VIRTAX_TEST_CHROMIUM` and `TRIAL_LOCK` as in the [VM trials](VM-TRIALS.md).

```sh
.venv/bin/python -m clients.native.benchmark --gpu --lock "$TRIAL_LOCK" --wait 300 \
  --codec av1-10 --height 1080 --fps 120 --rounds 4 --out .build/native-results/gpu.json
.venv/bin/python -m clients.native.vm_benchmark --gpu --lock "$TRIAL_LOCK" --wait 300 \
  --codec av1-10 --fps 120 --samples 48 --rounds 4 --out .build/native-results/gpu-vm.json
.venv/bin/python -m clients.native.app_trial --help
```

Add `--finish` to the replay to wait for the GPU after each picture.

## Real VM sessions

These are complete reports from the [VM trials](VM-TRIALS.md). Each row covers
four fresh VMs per viewer and 384 timed Space transitions, always in the order
native, Chromium, Chromium, native. App `f855ee5`, worker `14c17a0`, 1080p
Range and 720p Slipstream, 60 fps, balanced, software decoding, sandboxed
Chromium 159 and IPv4 loopback. Response runs from the viewer's input handler
to the return of the draw that shows the change. Values are p50 / p95 / p99
in milliseconds.

| Game | Viewer | Response | Packet to draw | Draw interval | Pictures | Gaps >25 ms | Cores | PSS MiB |
| --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: |
| Range AV1 | Native | 23.47 / 33.76 / 36.50 | 3.61 / 4.80 / 5.46 | 16.62 / 18.54 / 19.68 | 1,584 | 1 | 0.59 | 67 |
|  | Chromium | 30.60 / 39.60 / 42.50 | 8.70 / 10.20 / 10.70 | 16.70 / 18.70 / 19.80 | 1,739 | 0 | 1.61 | 919 |
| Range H.264 | Native | 22.56 / 33.85 / 35.23 | 2.12 / 2.67 / 2.84 | 16.65 / 18.41 / 19.35 | 1,567 | 1 | 0.26 | 65 |
|  | Chromium | 29.50 / 39.40 / 42.10 | 7.60 / 9.10 / 9.80 | 16.60 / 18.90 / 20.50 | 1,710 | 4 | 1.22 | 900 |
| Slipstream AV1 | Native | 21.22 / 28.99 / 30.28 | 2.67 / 3.47 / 3.72 | 16.64 / 18.11 / 18.93 | 1,524 | 1 | 0.40 | 51 |
|  | Chromium | 25.50 / 33.60 / 34.50 | 5.60 / 6.70 / 7.10 | 16.70 / 18.30 / 19.20 | 1,613 | 0 | 1.41 | 838 |
| Slipstream H.264 | Native | 20.91 / 28.05 / 29.95 | 2.13 / 2.89 / 3.00 | 16.66 / 18.15 / 19.01 | 1,514 | 0 | 0.22 | 48 |
|  | Chromium | 25.60 / 33.30 / 34.50 | 5.70 / 7.00 / 7.30 | 16.70 / 18.40 / 19.20 | 1,625 | 1 | 1.17 | 836 |

The stream arrived at the same bitrate in both viewers, within 0.2 Mbps, and
no encoded picture went missing between first and last draw. Native had the
lower median response in each of the 16 pairs, by 2.8–9.8 ms. Pairs on one
shared host are repeats, not independent samples.

Main then moved Slipstream to 1080p and changed the encoder settings. One
further block per game on app `9698fb1` with worker `6610f78` gives 192
responses per row. Both viewers used 8-bit AV1.

| Game | Viewer | Response | Packet to draw | Gaps >25 ms | Cores | PSS MiB |
| --- | --- | --- | --- | ---: | ---: | ---: |
| Range AV1 | Native | 22.91 / 33.01 / 35.12 | 3.61 / 4.46 / 4.86 | 0 | 0.58 | 70 |
|  | Chromium | 32.60 / 41.20 / 43.80 | 8.90 / 10.20 / 10.50 | 0 | 1.59 | 957 |
| Slipstream AV1 | Native | 23.70 / 32.41 / 33.70 | 5.03 / 6.42 / 7.51 | 0 | 0.77 | 69 |
|  | Chromium | 29.70 / 33.90 / 35.20 | 9.40 / 10.90 / 11.40 | 0 | 2.02 | 922 |

Native led all four pairs, by 4.3–9.7 ms. At p95 Slipstream gained 1.5 ms.

Left out are an early pilot pair, runs cut short by an interruption and a Range
AV1 report that lost its eighth turn to a lock timeout after seven good runs.
None was dropped for its results. The guard also refused to start several times
while another game was active.

### Hit sound

Each Range run adds 12 clicks after the timing window. Both viewers scheduled a
sound for every hit. The estimates end when sound is handed to the audio device
or to Web Audio, not at a speaker. Values are p50 / p95 / p99.

| Build | Codec | Viewer | Click to score | Click to sound | Sound minus score |
| --- | --- | --- | --- | --- | --- |
| `f855ee5` | AV1 | Native | 30.50 / 36.30 / 37.28 | 21.35 / 28.97 / 31.06 | −7.84 / 5.20 / 6.01 |
|  |  | Chromium | 32.90 / 41.90 / 44.80 | 36.35 / 42.60 / 47.98 | 3.60 / 9.43 / 22.88 |
| `f855ee5` | H.264 | Native | 26.75 / 36.47 / 38.98 | 20.25 / 27.93 / 33.79 | −7.12 / 6.47 / 8.84 |
|  |  | Chromium | 32.60 / 39.10 / 40.90 | 36.23 / 43.64 / 46.44 | 3.33 / 12.35 / 22.37 |

The desktop client schedules sound about 15 ms sooner and often before the
picture. It gets there with a nearly empty queue, as the
[replay](#synthetic-audio-timing) shows, which leaves less protection against
dropouts on a real device.

### Game picture conversion

One second of each game's compressed pictures, captured once and decoded by both
viewers. Errors are absolute RGB levels against a CPU decode. The guests tag
BT.601 color with BT.709 primaries and the sRGB transfer curve.

| Source | Native mean / max | Chromium mean / max | Between viewers mean / max |
| --- | --- | --- | --- |
| Range AV1 | 0.33 / 1 | 0.06 / 1 | 0.28 / 1 |
| Range H.264 | 0.33 / 1 | 0.06 / 1 | 0.27 / 1 |
| Slipstream AV1 | 0.35 / 1 | 0.12 / 1 | 0.35 / 1 |
| Slipstream H.264 | 0.34 / 1 | 0.12 / 1 | 0.33 / 2 |

The synthetic pattern [below](#synthetic-fidelity) favored native. Its saturated
edges and incomplete color tags do not represent these game pictures.

## Reproduce a paired replay

Start with the [native build and tests](README.md#build-on-linux). Chromium here
runs in a fresh sandboxed profile. These commands use only generated
data, throwaway loopback libraries, software encoders and software decoders.

```sh
.venv/bin/python -m playwright install chromium --only-shell
mkdir -p .build/native-results
for height in 720 1080; do
  for codec in av1 h264; do
    .venv/bin/python -m clients.native.benchmark --codec "$codec" --height "$height" \
      --fps 60 --seconds 6 --rounds 4 --out ".build/native-results/$height-$codec.json"
  done
done
```

When the Playwright shell is unavailable under local sandbox policy, set
`VIRTAX_TEST_CHROMIUM` to a trusted, sandbox-compatible Chromium headless
shell as in the [test sign-in instructions](README.md#try-it-without-a-gpu-or-real-account).
Use the same executable for replay and VM runs. Use a fresh output path each time.
A report includes a digest of the ordered
wire payloads, the mode, separate per-run timings, pooled distributions and
image errors. An incomplete run may leave a partial file. Check the run counts.
The script does not save frames, audio, URLs, account data, input text or
process identifiers.

### Method

- Tested on the server itself, a shared Ubuntu 24.04 ARM64 GB10. No separate
  client display was available. Python 3.12.3, GCC 13.3, SDL 2.30.0, FFmpeg
  6.1.1, sandboxed Chromium 159.0.8154.112. Browser and launcher files match
  app main `ff6f8f3`. No production web changes. Both viewers use the same IPv4
  loopback route, one at a time, with a fresh process tree for every run.
- Generate one 7 s stream per mode with FFmpeg testsrc2 plus a flashing marker,
  8-bit 4:2:0 limited-range BT.709, no B frames. Replay identical compressed
  pictures and 10 ms stereo PCM packets in real time through the launcher's
  socket. Only the guest and packet source are simulated. Four pairs alternate
  order, native first in pairs one and three. Omit the first second, leaving
  1,440 draws per viewer per mode, 1,436 intervals. All eight runs per mode
  must negotiate balanced quality at the specified size and rate. A hint
  in the test page hides AV1 support for H.264, as in the project VM benchmark.
- Start the clock at the WebSocket message callback or receive return. Stop
  after `drawImage` on the application canvas or after conversion to an SDL
  RGB surface. The native device path, present, browser compositor, display
  sync and scanout are outside this comparison. A draw call returning is
  not a GPU completion signal. No replay result measures guest response.
- Pool samples within a mode and viewer. Use nearest ranks at 50%, 95% and
  99% (in that order, milliseconds). Never measure gaps across sessions.
  Count missing source IDs and gaps over 1.5 nominal periods separately.
  The number of pictures between application receive and draw peaked at one
  in both clients. This excludes the OS and transport queues.
- CPU is Linux user plus system seconds divided by elapsed seconds, in cores.
  Memory is proportional set size in MiB at the end of the measured window.
  Both include the test client. Chromium also includes Playwright, its driver
  and the whole browser tree, ten processes here versus one native process.
  These figures cover the full harness. Incremental tab memory is unknown.
  The launcher and encoder are excluded. Summary CPU and PSS use the middle
  lower-ranked run out of four.

### Software replay at 60 fps

| Source | Viewer | Packet to draw p50 / p95 / p99 | Draw interval p50 / p95 / p99 | Gaps >25 ms | Cores | PSS MiB |
| --- | --- | --- | --- | ---: | ---: | ---: |
| 720p AV1 | Native | 2.25 / 2.89 / 3.17 | 16.64 / 17.70 / 18.11 | 0 | 0.22 | 56 |
|  | Chromium | 5.20 / 6.20 / 6.80 | 16.70 / 18.10 / 18.80 | 1 | 1.07 | 815 |
| 720p H.264 | Native | 1.01 / 1.40 / 1.57 | 16.68 / 17.65 / 18.04 | 3 | 0.10 | 47 |
|  | Chromium | 4.10 / 5.10 / 5.30 | 16.70 / 17.80 / 18.30 | 0 | 0.88 | 802 |
| 1080p AV1 | Native | 4.31 / 5.66 / 6.07 | 16.68 / 18.03 / 18.60 | 2 | 0.43 | 76 |
|  | Chromium | 8.80 / 10.30 / 10.90 | 16.70 / 18.80 / 20.00 | 0 | 1.46 | 921 |
| 1080p H.264 | Native | 2.20 / 2.92 / 3.01 | 16.66 / 17.60 / 17.87 | 0 | 0.19 | 56 |
|  | Chromium | 7.40 / 8.80 / 9.70 | 16.70 / 18.40 / 19.30 | 0 | 1.27 | 890 |

Both drew all 5,760 measured pictures. Native saved 2.95–5.20 ms at the
median, and had a lower median in each of the 16 pairs. Its p99 intervals
were slightly tighter, but it had five gaps above 25 ms to Chromium's one.
This is mixed evidence for consistency.

A preceding run with the project's standard Playwright software fixture
(Chromium 161.0.8219.4) gave 2.96–4.99 ms and four such gaps, all native.
The numbers above come from a separate repeat with the sandbox explicitly
enabled, a different Chromium build and a new home per browser process.
The four packet digests and sampled fidelity results were unchanged. These
runs cannot isolate the effect of any one browser setting.

At 1080p AV1, native median decode took 3.51 ms and conversion 1.13 ms.
Chromium took 3.10 ms from decode submission to the output draw and 5.70 ms
inside the canvas call. The larger difference was in software rendering.
At both resolutions native makes one padded compressed packet copy and
writes 3,686,400 or 8,294,400 bytes of BGRA per converted frame. It does no
hardware download, texture upload or present in this test. WebCodecs
internal copies are opaque. See the per-run JSON for stage distributions.

### Synthetic audio timing

For each of 48 matched instants per mode a pulse is due at the same source
time as a picture. Subtract the picture draw time from the estimated audio
start. Estimate SDL start from queued bytes just before enqueue and Web Audio
start from the requested start time relative to the context clock. A positive
number means audio scheduled later. These are different software clocks
mapped to each client's monotonic time. They exclude device latency and do
not measure audible sync.

| Source | Native estimated offset p50 / p95 / p99 | Chromium estimated offset p50 / p95 / p99 | Native queue empty on arrival |
| --- | --- | --- | ---: |
| 720p AV1 | 0.13 / 2.06 / 2.09 | 9.00 / 10.91 / 11.18 | 42.5% |
| 720p H.264 | 0.16 / 2.20 / 3.45 | 9.71 / 11.68 / 11.88 | 61.2% |
| 1080p AV1 | 0.19 / 4.80 / 27.64 | 8.38 / 28.14 / 30.07 | 21.4% |
| 1080p H.264 | 0.19 / 2.18 / 2.23 | 10.14 / 19.59 / 20.25 | 39.3% |

All 2,800 audio packets per mode and client were scheduled including warmup.
The dummy SDL device often drained the queue completely. A later packet could
underrun. Queued bytes exclude the block already handed to the device.
Neither a small offset nor successful enqueue guarantees continuous sound.

### Synthetic fidelity

In a separate untimed pass, sample RGB at (4, 4) and every eighth pixel on
both axes on frames 1, 30 and 60. Compare with the original uncompressed
planes using the BT.709 limited-range matrix and the corresponding 2×2 chroma
sample. This covers 43,200 positions at 720p or 97,200 at 1080p. PSNR uses
all sampled RGB channels and a peak of 255. The JSON also gives mean,
99th-percentile and maximum absolute channel error. The same compressed bytes
go to both clients. Different chroma interpolation, rounding and conversion
paths affect the results.

| Source | Target / measured video Mbps | SHA-256 prefix | Native PSNR dB | Chromium PSNR dB | Between viewers dB | Between viewers p99 absolute error |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| 720p AV1 | 8 / 7.54 | `c2408adf004a` | 41.41 | 40.22 | 45.96 | 4 |
| 720p H.264 | 8 / 7.96 | `ee056228cfe6` | 41.17 | 39.95 | 45.82 | 5 |
| 1080p AV1 | 18 / 17.00 | `55504fbd693d` | 42.16 | 40.76 | 46.04 | 4 |
| 1080p H.264 | 18 / 18.19 | `3d3f34b225e5` | 42.07 | 40.76 | 46.07 | 4 |

The SDL surface was closer to this mathematical reference. The fixed sampling
phase and synthetic pattern limit how far that observation carries. It does
not establish a visible benefit on a desktop, a game, or a color-managed display.

## Software replay at 120 fps

Repeat the four replay commands with `--fps 120` and new output paths.
The same sandboxed Chromium build, client, route, six-second steady window
and alternating order were used here. The web player and launcher match
app main `f1d8366`. Each row covers 2,880 draws and 2,876 intervals.
The in-flight column counts pictures received by the application that it
has yet to draw. The long-gap threshold is 12.5 ms. There were no missing
pictures. All medians of per-run throughput were within 0.1 fps of 120.

| Source | Viewer | Packet to draw p50 / p95 / p99 | Draw interval p50 / p95 / p99 | Peak in flight | Long gaps | Cores | PSS MiB |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: |
| 720p AV1 | Native | 2.24 / 2.87 / 3.14 | 8.34 / 9.28 / 9.65 | 1 | 0 | 0.43 | 56 |
|  | Chromium | 5.20 / 6.10 / 6.60 | 8.30 / 9.60 / 10.10 | 3 | 3 | 1.54 | 829 |
| 720p H.264 | Native | 0.96 / 1.35 / 1.41 | 8.36 / 9.05 / 9.30 | 1 | 0 | 0.16 | 51 |
|  | Chromium | 4.20 / 5.10 / 5.40 | 8.40 / 9.30 / 9.90 | 2 | 2 | 1.26 | 840 |
| 1080p AV1 | Native | 4.41 / 5.32 / 5.59 | 8.33 / 9.43 / 9.93 | 1 | 0 | 0.78 | 81 |
|  | Chromium | 9.30 / 16.40 / 17.80 | 8.40 / 10.70 / 11.40 | 4 | 9 | 2.38 | 944 |
| 1080p H.264 | Native | 2.11 / 2.84 / 2.92 | 8.40 / 9.03 / 9.35 | 1 | 0 | 0.34 | 61 |
|  | Chromium | 7.00 / 16.80 / 25.00 | 8.30 / 9.40 / 10.40 | 3 | 8 | 1.90 | 913 |

The pipeline delivered similar throughput while some Chromium packets took
multiple frame periods to reach the application canvas. Native had the
lower median in all 16 pairs, by 2.59–5.27 ms within individual pairs.
Its p99 intervals were tighter at this rate and it had zero long gaps
to Chromium's 22. The 60 fps series above had a different long-gap outcome.
Pairs share the same machine and workload. They are repeat observations
on one host, without statistical independence across draws.

All 2,800 audio packets per mode and client were scheduled. For 48 paired
pulses per mode the estimates below include the same dummy-device limitations.

| Source | Native audio minus draw p50 / p95 / p99 | Chromium audio minus draw p50 / p95 / p99 | Native queue empty on arrival |
| --- | --- | --- | ---: |
| 720p AV1 | 0.14 / 2.14 / 2.24 | 9.19 / 29.94 / 30.41 | 45.2% |
| 720p H.264 | 0.12 / 2.15 / 2.71 | 10.24 / 31.50 / 32.49 | 55.8% |
| 1080p AV1 | 0.14 / 2.13 / 2.18 | 26.70 / 36.64 / 36.66 | 27.8% |
| 1080p H.264 | 0.16 / 2.21 / 2.83 | 6.78 / 8.80 / 9.41 | 41.3% |

The untimed reference pass samples frames 1, 60 and 120 at this rate.

| Source | Target / measured video Mbps | SHA-256 prefix | Native PSNR dB | Chromium PSNR dB | Between viewers dB | Between viewers p99 absolute error |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| 720p AV1 | 14 / 13.22 | `f031d289029f` | 40.25 | 39.23 | 45.81 | 4 |
| 720p H.264 | 14 / 14.00 | `af6ee7bdb969` | 39.36 | 37.96 | 43.76 | 6 |
| 1080p AV1 | 30 / 28.18 | `c8c9e7f961b7` | 40.19 | 39.19 | 45.89 | 4 |
| 1080p H.264 | 30 / 29.96 | `39ea63d05827` | 40.36 | 38.88 | 43.98 | 4 |

## Hardware decoding and presentation

On a prepared GB10 whose SDL has an OpenGL renderer, run each mode twice with
`TRIAL_LOCK` set as in the [VM trials](VM-TRIALS.md#prerequisites).

```sh
.venv/bin/python -m clients.native.gpu_probe --lock "$TRIAL_LOCK" \
  --path all --height 1080 --fps 60 --codec av1 --game-colors
.venv/bin/python -m clients.native.gpu_probe --lock "$TRIAL_LOCK" \
  --path all --height 1080 --fps 60 --codec av1 --game-colors --reverse
```

This encodes a synthetic picture first, then holds the lock for one short
render per path, each in a fresh process with the same packets. Each run drops
one second, then times three. The color tags are those of the VM encoders.
Before timing, a flat spot in each of six color bars must match the CPU
reference within 3 levels. This check exposed the
[AV1 matrix error](https://github.com/wezn/virtax-gaming/pull/85) in FFmpeg 6.1.
All accepted runs were within one level.

The clock runs from the start of packet parsing until `glFinish` returns after
the swap. The surface path has no GPU work and stops when the RGB conversion
returns. SDL used its offscreen video driver and NVIDIA's OpenGL. There is no
window system, compositor, swap interval or display in these numbers. Ranges
are the two runs, in milliseconds.

| Source | Path | p50 | p95 | p99 | Cores |
| --- | --- | --- | --- | --- | --- |
| 720p60 AV1 | CPU decode, RGB surface | 2.50–2.81 | 3.11–3.51 | 3.49–4.34 | 0.19–0.22 |
|  | CPU decode, SDL texture | 2.55–2.59 | 3.19–3.33 | 3.62–3.62 | 0.20–0.20 |
|  | CUDA decode, SDL texture | 1.34–1.35 | 1.93–2.02 | 2.57–2.58 | 0.05–0.05 |
|  | CUDA decode, direct | 1.24–1.26 | 1.61–1.89 | 3.62–4.81 | 0.03–0.04 |
| 1080p60 AV1 | CPU decode, RGB surface | 4.66–4.66 | 5.47–5.63 | 5.76–5.83 | 0.41–0.42 |
|  | CPU decode, SDL texture | 4.22–4.82 | 5.03–5.38 | 5.40–5.76 | 0.39–0.44 |
|  | CUDA decode, SDL texture | 1.78–1.96 | 2.10–2.31 | 2.31–2.64 | 0.05–0.06 |
|  | CUDA decode, direct | 1.63–1.67 | 1.82–1.97 | 1.97–2.44 | 0.04–0.04 |
| 1080p60 H.264 | CPU decode, RGB surface | 2.27–2.29 | 2.69–2.94 | 2.94–3.04 | 0.16–0.18 |
|  | CPU decode, SDL texture | 1.30–1.37 | 1.52–1.57 | 1.65–1.71 | 0.09–0.10 |
|  | CUDA decode, SDL texture | 1.54–1.58 | 2.05–2.10 | 2.23–2.33 | 0.05–0.05 |
|  | CUDA decode, direct | 1.40–1.43 | 1.76–2.14 | 2.33–4.47 | 0.04–0.04 |
| 1080p120 AV1 | CPU decode, RGB surface | 4.28–4.41 | 5.26–5.29 | 5.78–5.80 | 0.72–0.73 |
|  | CPU decode, SDL texture | 3.79–3.84 | 4.46–4.60 | 4.81–4.93 | 0.66–0.68 |
|  | CUDA decode, SDL texture | 1.67–1.84 | 1.97–2.33 | 2.17–2.74 | 0.10–0.10 |
|  | CUDA decode, direct | 1.56–1.62 | 1.90–1.98 | 2.15–2.29 | 0.06–0.06 |

Hardware decoding matters for AV1. At 1080p it took about 0.9 ms against
3.5–4.5 ms on four CPU threads, and the CPU use fell by a factor of about
seven. H.264 gained no time from it at 1080p60.

For each CUDA frame the ordinary path copies 1.38 MB (720p) or 3.11 MB
(1080p) from the decoder to CPU memory, then uploads it again. Those two calls
take 0.5–0.7 ms together. The direct path replaced both with one copy between
GPU surfaces, which took 0.5–0.6 ms including the wait for its completion. It
was 0.10–0.33 ms faster at the median. It had seven gaps above 1.5 frame
periods across its 16 runs, and the ordinary CUDA path had none. This small
and uneven gain does not justify a second renderer tied to CUDA and OpenGL,
so it is not part of the client. The code remains on the unmerged
[`wezn/native-cuda-present-8947`](https://github.com/wezn/virtax-gaming/tree/3416d1cfe2f5014110cda50f0f2ab5fb5a30ec33/clients/native)
branch for anyone with a discrete GPU, where copies across the bus may
cost more than they do in the GB10's shared memory.

## Check the input clocks without a VM

Use the same sandboxed browser setup and run

```sh
.venv/bin/python -m clients.native.response_check
.venv/bin/python -m clients.native.response_check --codec h264
```

A simulated guest receives Space, waits 50 ms and changes the picture. On
the Slipstream stream it acknowledges the input number before it sets the
boost flag. For Range it changes the light in the encoded picture. The native
probe and the browser's existing `tools/launcher/vm_bench.js` must both see
the change on a drawn picture. The opening press and release prime each
game. Six subsequent transitions must each include the delay, allowing
1 ms for clock precision.

Both clients passed all 48 measured transitions across the two game formats
and two codecs. This checks the endpoints only. It does not measure the
response of a game, OS input dispatch or physical display.

The simulated Range also checks three clicks after the timing window.
It waits 50 ms before lighting the score marker, then another 50 ms before
sending a 10 ms stereo PCM block with an impulse 5 ms in. The test requires
both the draw and the scheduled sample to include their respective delays.
For [real VM trials](VM-TRIALS.md), the optional hit and RGB checks are
separate from the timed Space responses.
