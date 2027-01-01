# Experimental desktop viewer measurements

Use the browser as the default. The Linux prototype saves time between delivery
to the application and return from a software draw on this machine. The
following comparison cannot tell when the monitor showed a pixel or when a
speaker made sound. It also cannot predict performance on another client.

## Reproduce a paired replay

Start with the [native build and tests](README.md#build-on-linux). Chromium here
is the project's Playwright test browser. These commands use only generated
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

Use a fresh output path each time. A report includes a digest of the ordered
wire payloads, the mode, separate per-run timings, pooled distributions and
image errors. An incomplete run may leave a partial file. Check the run counts.
The script does not save frames, audio, URLs, account data, input text or
process identifiers.

### Method

- Tested on the server itself, a shared Ubuntu 24.04 ARM64 GB10. No separate
  client display was available. Python 3.12.3, GCC 13.3, SDL 2.30.0, FFmpeg
  6.1.1, Chromium 161.0.8219.4. Browser and launcher files match app main
  `267c303`. No production web changes. Both viewers use the same IPv4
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
  in native and two in Chromium. This excludes the OS and transport queues.
- CPU is Linux user plus system seconds divided by elapsed seconds, in cores.
  Memory is proportional set size in MiB at the end of the measured window.
  Both include the test client. Chromium also includes Playwright, its driver
  and the whole browser tree, nine processes here versus one native process.
  These are harness costs, not estimates of incremental tab memory. The
  launcher and encoder are excluded. Summary CPU and PSS use the middle
  lower-ranked run out of four.

### Software replay at 60 fps

| Source | Viewer | Packet to draw p50 / p95 / p99 | Draw interval p50 / p95 / p99 | Gaps >25 ms | Cores | PSS MiB |
| --- | --- | --- | --- | ---: | ---: | ---: |
| 720p AV1 | Native | 2.14 / 2.77 / 3.02 | 16.66 / 17.70 / 18.09 | 1 | 0.22 | 56 |
| | Chromium | 5.10 / 6.20 / 6.50 | 16.70 / 18.00 / 18.50 | 0 | 0.99 | 797 |
| 720p H.264 | Native | 0.93 / 1.39 / 1.63 | 16.61 / 17.57 / 18.03 | 2 | 0.09 | 47 |
| | Chromium | 4.10 / 5.20 / 5.40 | 16.70 / 17.90 / 18.50 | 0 | 0.84 | 783 |
| 1080p AV1 | Native | 4.18 / 5.45 / 5.87 | 16.67 / 18.07 / 18.66 | 1 | 0.43 | 76 |
| | Chromium | 9.10 / 10.60 / 11.10 | 16.60 / 18.60 / 19.70 | 0 | 1.45 | 903 |
| 1080p H.264 | Native | 2.01 / 2.84 / 2.97 | 16.68 / 17.74 / 18.37 | 0 | 0.17 | 56 |
| | Chromium | 7.00 / 8.50 / 8.90 | 16.70 / 18.60 / 19.40 | 0 | 1.24 | 874 |

Both drew all 5,760 measured pictures. Native saved 2.96–4.99 ms at the
median. Its p99 intervals were slightly tighter, but all four gaps above
25 ms were native. This is mixed evidence for consistency.

At 1080p AV1, native median decode took 3.40 ms and conversion 0.47 ms.
Chromium took 3.20 ms from decode submission to the output draw and 5.90 ms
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
| 720p AV1 | 0.17 / 2.16 / 2.19 | 17.47 / 24.97 / 25.93 | 45.8% |
| 720p H.264 | 0.14 / 2.78 / 8.80 | 15.00 / 24.87 / 26.23 | 60.6% |
| 1080p AV1 | 0.21 / 2.22 / 14.83 | 12.97 / 19.70 / 20.53 | 23.3% |
| 1080p H.264 | 0.19 / 2.16 / 14.84 | 16.30 / 25.20 / 29.33 | 46.1% |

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
