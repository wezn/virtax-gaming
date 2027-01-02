# 1440p120 and 4K60 on a host desktop

Use **Stream settings** in the library. Choose the desktop resolution,
then the frame rate marked **AV1**. Start with **Balanced**. Check the
game's own render resolution and frame counter, use fullscreen and open
**Stream performance**. Its mode line describes the decoded video. The
scaling label compares it with the intended viewport in device pixels.
An upscaled 1080p stream still has 1080 rows of video.

| Host desktop | Economy | Balanced | High | Ultra | Link allowance for Balanced |
| --- | ---: | ---: | ---: | ---: | ---: |
| 2560 × 1440 at 120 fps | 24 | 48 | 60 | 72 | 61 Mbps |
| 3840 × 2160 at 60 fps | 32 | 56 | 68 | 80 | 71 Mbps |

The tiers are video targets in Mbps. The allowance uses the encoder peak
(1.23 × target, rounded) plus 2 Mbps for audio. Leave more room for
other traffic. For rapid aiming, try 1440p120 on a fast display. For
small text, try 4K60 on a 4K display. If the game or browser struggles,
choose 1440p60 or 4K30. At a fixed resolution this also lets more of the
bitrate go to each frame. The default stays 1080p60 at 18 Mbps.

## Where the faster rates apply

- The library offers `fastDesktop` separately from its ordinary `rates`.
  The desktop starts with the ordinary 60 or 30 fps setting. A current
  desktop reports `fastDesktop: true` in its session. An old session can
  still be resumed at its usual rates.
- The browser probes WebCodecs for AV1 Main profile, level 5.1 High tier at the
  selected dimensions, first 10-bit then 8-bit. The authenticated stream
  requires an explicit `fast=1`, the matching `fps` and `codec=av1-10` or
  `codec=av1`. Both the gateway and the desktop validate this selection.
  No new message types are required. The peak stays below 100 Mbps.
  The GB10 encoder rejected the higher 118 and 123 Mbps peaks tested here.
- Switching onto a fast stream from an ordinary one probes again and
  reconnects to the running desktop. On that connection the player can
  change rates, scale down and recover in place. A busy decoder or slow
  canvas can prompt an ordinary-rate retry. A hardware encoder startup
  failure tries the ordinary rate before the existing CPU fallback.
- Browser defaults for ordinary streams and VM titles remain separate
  from this choice. H.264, old viewers, the native VM client and the
  fixed VM displays retain their existing rates. No worker upgrade is
  needed. The [HDR experiment](HDR-PROBE.md) is separate. Both new
  modes carry SDR from an 8-bit desktop.

## What the measurements support

All results come from one Ubuntu ARM64 GB10 with a headless browser on
the same host. Refresh above 60 Hz, network limits and device limits were
**simulated**. Details and exclusions follow in each section.

| Question | Result |
| --- | --- |
| Does the picture reach 95% of the target rate? | Yes with the moving canyon scene, including beside a competing CUDA job. 1440p120 drew 116.5–119.9 distinct fps and 4K60 drew 59.9–60.0. |
| And with a heavier game? | No. The storm scene rendered only 105.7 and 49.5 fps, so the stream could not reach 120 or 60. |
| Is native video sharper than upscaled 1080p at the same bitrate? | Yes. One-pixel lines kept over 99% of their contrast. They kept under 1% in upscaled 1080p. |
| Do the existing rates respond as before? | The pooled p95 changed by −0.4 to +0.9 ms. An earlier 4K30 pilot measured +2.2 ms, over the 2 ms goal. |
| Does a slower client keep playing? | Yes, at a lower rate or size. Short drops in bandwidth can still cause gaps of about half a second. |
| Has a physical 120 Hz, 4K or HDR display shown it? | No. That remains unverified. |

## Picture detail and bitrate

A generated storm adds moving rain and flashes to the canyon scene.
Each row encodes the same 120 source frames at the indicated size and
time base. The 1080p controls downsample before encoding and enlarge the
result with Lanczos for scoring. They isolate resolution loss at a similar
payload rate. They simulate neither a different game's rendering nor the
player's exact scaling filter.

| Source → video | Target → actual Mbps | Mean / worst VMAF NEG | Y PSNR dB | SSIM | Text error | Line contrast |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1440p120 → 1080p upscaled | 48 → 48.77 | 89.75 / 84.66 | 35.11 | .9986 | 15.71 | 0.21% |
| 1440p120 native | 24 → 23.52 | 93.94 / 84.61 | 44.74 | .9952 | 5.29 | 100.42% |
| 1440p120 native | 48 → 48.56 | 98.74 / 92.46 | 49.61 | .9988 | 2.57 | 99.58% |
| 1440p120 native | 60 → 59.30 | 99.37 / 93.65 | 50.99 | .9991 | 2.20 | 99.58% |
| 1440p120 native | 72 → 72.22 | 99.81 / 94.39 | 52.26 | .9993 | 1.99 | 99.63% |
| 4K60 → 1080p upscaled | 56 → 56.54 | 88.51 / 82.26 | 36.16 | .9994 | 25.06 | 0.16% |
| 4K60 native | 32 → 32.20 | 98.37 / 90.71 | 48.59 | .9984 | 3.97 | 99.74% |
| 4K60 native | 56 → 56.23 | 99.93 / 93.99 | 52.44 | .9994 | 2.39 | 99.81% |
| 4K60 native | 68 → 68.46 | 99.96 / 94.62 | 53.65 | .9995 | 2.08 | 99.81% |
| 4K60 native | 80 → 80.49 | 99.96 / 95.02 | 54.57 | .9996 | 1.93 | 99.56% |

All rows use 10-bit AV1. The opening picture scored lowest on NEG in
every row. Text error is RMS difference in 8-bit luma codes on that
picture. Lower is better. Contrast is relative to the original alternating
one-pixel lines. Ringing can take this above 100%. At 4K the two 56 Mbps
rows have almost identical SSIM and very different text. Look at the
one-to-one crops. Use the following matched errors for the other regions.

| Balanced, frame 0 | Dark ramp | Moving terrain | Particles | Cockpit shadows |
| --- | ---: | ---: | ---: | ---: |
| 1440p120 native | 1.48 | 1.86 | 1.80 | 1.41 |
| 1080p120 upscaled to 1440p | 1.68 | 2.05 | 2.12 | 1.58 |
| 4K60 native | 1.53 | 1.64 | 1.82 | 1.14 |
| 1080p60 upscaled to 4K | 1.75 | 1.82 | 3.19 | 1.15 |

After frame 0, the lowest native luma PSNR on Balanced was 48.69 dB
at frame 41 and 51.32 dB at frame 72 respectively. The upscaled minima
were 34.93 and 35.74 dB on different frames. At the same targets, 8-bit
AV1 scored 98.34 and 99.84 mean NEG. Use these results to choose a
starting point. A different game can spend its bits quite differently.
High helps more here at 1440p120. At 4K60 the full-frame score is already
near its ceiling on Balanced.

Two separate live captures used the lighter canyon scene. The first 240
packets of each, including startup, contained 239 distinct source serials.
Replaying the exact serials and key states gave mean / worst NEG of
99.91 / 92.81 at 1440p120 and 99.96 / 94.36 at 4K60. The comparison
scores decoded pixels before presentation. It excludes browser scaling,
compositing and the panel.

## From rendering to the browser

The private test application rendered a moving canyon, particles, fine
text and a shadow ramp on the GB10. It aimed for 150 renders/s at
2560 × 1440 or 90 at 3840 × 2160. Each picture carries a serial and a
key state. Full-size X11 capture fed BGR0 to NVENC. The authenticated
launcher forwarded AV1 to Chromium on the same host. WebCodecs decoded
to I420P10. We checked the GL viewport, capture arguments, the first
compressed picture, decoded planes and canvas dimensions separately.

The first two runs lasted 60 seconds. Each remaining run lasted 30 seconds
and added one condition. Storm adds rain and flashes. CUDA runs a separate
competing job. Link simulates 100 Mbps with 10 ms each way. All used
Balanced and simulated compositor ticks at the requested rate. Distinct
counts changed serials at canvas draw. Sampled counts those still visible
to an animation callback. Neither counter establishes panel scanout.

| Run | Render fps | Encode → decode fps | Distinct → sampled fps | Repeats, missed slots | Video Mbps |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1440p120 | 150.00 | 119.98 → 119.98 | 119.93 → 118.82 | 3, 4 | 49.79 |
| 4K60 | 89.97 | 60.00 → 60.00 | 59.97 → 59.93 | 2, 2 | 57.35 |
| 1440p120 storm | 105.70 | 105.70 → 105.70 | 105.60 → 105.44 | 3, 432 | 42.39 |
| 4K60 storm | 49.53 | 49.53 → 49.53 | 49.50 → 49.47 | 1, 315 | 46.05 |
| 1440p120 CUDA | 125.83 | 120.00 → 120.03 | 116.47 → 114.53 | 107, 106 | 49.73 |
| 4K60 CUDA | 73.24 | 60.00 → 60.00 | 59.90 → 57.57 | 3, 3 | 57.50 |
| 1440p120 link | 150.00 | 119.97 → 119.97 | 119.93 → 116.13 | 1, 2 | 49.78 |
| 4K60 link | 90.00 | 60.00 → 60.00 | 60.00 → 59.73 | 0, 0 | 57.28 |

Times below are in milliseconds. Input starts at synthetic key dispatch
and ends at the first canvas draw showing the change. Sample p95 extends
it to the first animation callback that sees the change. Fresh gaps are
between draws with different serials. Triples give p50, p95 and p99.

| Run | Input | Sample p95 | Fresh gap | Worst gap | Oldest picture |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1440p120 | 24.5 / 31.8 / 33.6 | 37.9 | 8.3 / 9.8 / 11.4 | 22.8 | 39.6 |
| 4K60 | 49.0 / 59.1 / 62.8 | 68.5 | 16.4 / 22.2 / 24.3 | 35.4 | 58.8 |
| 1440p120 storm | 50.5 / 57.3 / 59.9 | 61.7 | 9.4 / 11.5 / 12.4 | 25.7 | 48.4 |
| 4K60 storm | 107.5 / 123.1 / 129.7 | 132.7 | 20.2 / 24.5 / 26.7 | 35.8 | 94.0 |
| 1440p120 CUDA | 30.7 / 39.1 / 41.6 | 41.9 | 8.0 / 13.5 / 17.8 | 22.3 | 42.1 |
| 4K60 CUDA | 56.8 / 68.2 / 72.7 | 76.9 | 16.0 / 25.0 / 27.7 | 37.5 | 51.0 |
| 1440p120 link | 49.7 / 56.7 / 57.7 | 62.6 | 8.3 / 10.7 / 12.6 | 22.9 | 53.6 |
| 4K60 link | 82.2 / 92.4 / 96.0 | 105.7 | 16.7 / 20.3 / 22.7 | 25.9 | 74.8 |

Resource samples cover the **whole host**, including the game, browser
and any competing work. Video counts received payload bytes. Audio is
separate. The final column is scheduled audio time minus picture draw
time in ms. Positive values mean later sound. We matched single,
unambiguous signal changes between consecutive key events. Gaps in the
schedule count separately.

| Run | CPU % | GPU % | Encoder % | Watts | Audio Mbps | Matches, unmatched | Audio offset |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1440p120 | 33.2 | 49.4 | 33.1 | 36.8 | 1.54 | 455, 1 | 1.5 / 9.7 / 12.7 |
| 4K60 | 36.2 | 62.3 | 39.3 | 46.2 | 1.54 | 456, 0 | -3.5 / 10.2 / 14.5 |
| 1440p120 storm | 34.0 | 83.4 | 29.1 | 60.6 | 1.54 | 226, 1 | -23.6 / -15.0 / -12.7 |
| 4K60 storm | 27.6 | 84.5 | 31.8 | 63.8 | 1.54 | 197, 1 | -64.4 / -49.5 / -46.4 |
| 1440p120 CUDA | 29.4 | 95.0 | 33.1 | 68.3 | 1.54 | 226, 1 | 8.9 / 17.8 / 22.2 |
| 4K60 CUDA | 31.1 | 95.2 | 38.6 | 71.6 | 1.54 | 225, 1 | -17.0 / 7.8 / 25.3 |
| 1440p120 link | 27.6 | 49.9 | 32.9 | 37.8 | 1.54 | 227, 0 | 12.0 / 19.9 / 22.9 |
| 4K60 link | 31.1 | 62.3 | 38.3 | 43.3 | 1.54 | 224, 2 | -14.5 / 8.9 / 20.0 |

The storm runs drew nearly every frame that the game rendered. Their
missed slots come from the game. Beside the CUDA job the host GPU stayed
at 95% and 1440p120 repeated 107 pictures in 30 seconds, yet it drew
116.5 distinct fps. Three earlier attempts at that run stopped at the
host's thermal limit before they finished. They are excluded.

For the two one-minute runs, p95 time from a video message to a
WebCodecs output was 6.1 and 12.6 ms. From output to the start of drawing
it was 2.6 and 0.2 ms. The canvas call itself took 1.7 and 3.4 ms at
p95. These percentiles cannot be added. The player holds at most one
extra decoded picture for pacing when animation callbacks are fast
enough. A later output flushes it. It acknowledges pictures after drawing.

Both runs sampled all 457 injected key changes. The longest waits to
draw a changed key were 43.9 and 65.3 ms. Sound used 1.54 Mbps of PCM.
We saw no scheduled gap in either run. One of the 456 intervals at
1440p lacked an unambiguous match. The other 455 had a median offset
of +1.5 ms. All 456 matched at 4K, with a median of −3.5 ms.
These figures exclude the end device's audio and display delay.

## Tier and link checks

The tier tests use the lighter scene over loopback. Each non-default
tier ran for 20 seconds. The Balanced rows are the 60-second runs above.
The storm tests use simulated links at the allowance shown in Stream
settings with 10 ms each way, for 24 seconds on Economy or 30 seconds on
Balanced. These figures count only **native** pictures. A lower-resolution
draw cannot make up a missing native picture.

| Mode | Tier | Simulated limit | Video Mbps | Distinct / sampled fps | Input p50 / p95 / p99, ms | Worst gap, ms |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 1440p120 | Economy | — | 23.95 | 120.00 / 119.50 | 23.5 / 29.6 / 31.6 | 18.7 |
| 1440p120 | Balanced | — | 49.79 | 119.93 / 118.82 | 24.5 / 31.8 / 33.6 | 22.8 |
| 1440p120 | High | — | 60.82 | 119.90 / 119.75 | 25.1 / 32.0 / 35.0 | 17.1 |
| 1440p120 | Ultra | — | 73.94 | 119.90 / 118.60 | 26.3 / 33.3 / 37.2 | 16.8 |
| 1440p120 | Economy storm | 32 Mbps | 20.47 | 105.66 / 105.53 | 77.3 / 85.2 / 89.3 | 17.4 |
| 1440p120 | Balanced storm | 61 Mbps | 42.75 | 106.50 / 106.34 | 78.6 / 85.9 / 88.0 | 17.3 |
| 4K60 | Economy | — | 32.91 | 60.00 / 59.90 | 47.4 / 58.6 / 61.3 | 27.0 |
| 4K60 | Balanced | — | 57.35 | 59.97 / 59.93 | 49.0 / 59.1 / 62.8 | 35.4 |
| 4K60 | High | — | 69.69 | 59.95 / 57.65 | 55.5 / 66.6 / 68.8 | 29.4 |
| 4K60 | Ultra | — | 81.93 | 60.04 / 59.79 | 54.2 / 67.1 / 68.7 | 26.3 |
| 4K60 | Economy storm | 41 Mbps | 26.18 | 49.33 / 49.29 | 139.8 / 155.7 / 163.0 | 32.5 |
| 4K60 | Balanced storm | 71 Mbps | 45.62 | 49.03 / 49.03 | 143.0 / 159.0 / 163.6 | 31.1 |

## Existing rates

Two 35-second runs per build and mode on the same host, reversing the
build order for the second set. The reference was `26ca17f`. The test
build included the opt-in code with the same defaults. The game rendered
at 149 Hz for 1080p and 97 Hz for the other sizes to sample different
phases between render and capture. All controls used 10-bit AV1, Balanced,
Vulkan and the default headless compositor. Times are milliseconds from
injected key event to the first draw of its changed state. Pooling all
532 events per build and mode gives these results.

| Mode | Main p50 / p95 / p99 | Feature p50 / p95 / p99 | p95 difference | Pair 1 / pair 2 p95 differences |
| --- | ---: | ---: | ---: | ---: |
| 1080p120 | 19.4 / 24.6 / 25.6 | 19.2 / 24.2 / 25.2 | -0.4 | -0.1 / -0.8 |
| 1440p60 | 31.9 / 41.8 / 44.9 | 31.6 / 41.1 / 45.4 | -0.7 | -0.1 / -1.3 |
| 4K30 | 60.9 / 78.6 / 84.2 | 61.6 / 79.5 / 84.8 | +0.9 | +1.1 / +1.8 |

Each source rendered at the requested desktop size. X11 capture,
compressed and decoded dimensions matched. The 60 Hz headless compositor
could not sample every 1080p120 draw. The two slot counters below are
repeat draws and the shortfall in distinct draws against the requested
rate. Endpoints alone can cost one slot.

| Mode and build | Encoded / decoded fps | Distinct / sampled fps | Repeats / missed | Video Mbps | Fresh gap p50 / p95 / p99 | Max gap |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1080p120 main | 120.02 / 120.00 | 119.99 / 60.00 | 1 / 1 | 29.93 | 8.3 / 10.4 / 11.3 | 14.6 |
| 1080p120 new | 120.00 / 120.00 | 119.97 / 59.98 | 2 / 2 | 29.92 | 8.3 / 10.4 / 11.3 | 18.3 |
| 1440p60 main | 60.00 / 60.00 | 60.00 / 57.64 | 0 / 0 | 32.54 | 16.7 / 19.6 / 20.8 | 26.7 |
| 1440p60 new | 60.00 / 60.00 | 60.00 / 59.97 | 0 / 0 | 32.54 | 16.7 / 19.7 / 21.0 | 23.0 |
| 4K30 main | 30.00 / 30.00 | 30.00 / 30.00 | 0 / 0 | 36.32 | 33.0 / 40.6 / 43.6 | 47.3 |
| 4K30 new | 30.02 / 30.00 | 29.99 / 29.98 | 1 / 1 | 36.33 | 32.8 / 40.8 / 43.5 | 49.7 |

An earlier comparison at the same 149 / 97 Hz render rates on the
previous base, `467377b`, gave p95 differences of +0.4, −0.4 and −0.5 ms.
A pilot with a 150 / 90 Hz source gave pooled p95 differences
of −0.4, +1.4 and +2.2 ms in that order. The two 4K30 pairs differed by
+4.5 and −1.5 ms. At 90 Hz the game and a 30 Hz capture can keep a fixed
phase. The packet-to-canvas p95 was nearly unchanged. The 2 ms goal is
sensitive to run order and render timing, especially for 4K30.

## Browser and fallback matrix

Chromium headless shell 161.0.8219.4 ran on the same Ubuntu ARM64 GB10
as the disposable desktop. It used a Vulkan canvas except for the last two
rows. Each simulated client restriction or encoder failure still exercised
a real capture, encoder and browser decoder. We checked the first
compressed picture of each sequence and the decoded pixel format. The
10-bit AV1 runs here used dav1d, a software decoder.

| Test | Request | Video during measurement | Distinct / sampled fps | Video Mbps | Input p95, ms |
| --- | --- | --- | ---: | ---: | ---: |
| 10-bit AV1 hidden | 1440p120 | 1440p120 I420 AV1 | 119.95 / 119.76 | 49.63 | 27.8 |
| 10-bit AV1 hidden | 4K60 | 2160p60 I420 AV1 | 59.95 / 58.91 | 56.92 | 59.8 |
| AV1 hidden | 1440p120 | 1440p60 I420 H.264 | 60.07 / 57.78 | 33.65 | 39.4 |
| AV1 hidden | 4K60 | 2160p30 I420 H.264 | 29.93 / 29.93 | 38.10 | 75.9 |
| Fast NVENC refused | 1440p120 | 1440p60 I420P10 AV1 | 60.00 / 60.00 | 32.40 | 37.5 |
| Fast NVENC refused | 4K60 | 2160p30 I420P10 AV1 | 30.00 / 30.00 | 36.34 | 81.8 |
| All NVENC refused | 1440p120 | 1440p30 I420 libx264 | 29.93 / 29.93 | 18.54 | 57.5 |
| All NVENC refused | 4K60 | 1080p30 I420 libx264, **upscaled** | 30.00 / 30.00 | 11.12 | 67.7 |
| Software canvas | 1440p120 | 1440p60 I420P10 AV1 | 60.00 / 58.88 | 32.37 | 47.7 |
| Software canvas | 4K60 | 2160p30 I420P10 AV1 | 29.47 / 28.94 | 32.34 | 110.7 |

The first two rows used 21 seconds and simulated refresh at 120 and
60 Hz. The other rows used the default headless compositor, with 14 seconds
per run or 17 for the software canvas. No scheduled audio gap occurred
in these intervals. Startup and encoder changes can take much longer.
The software canvas had already stepped down before timing began. At 4K
it also reduced bitrate once, then restored it at 30 fps. The longest gap
between distinct pictures reached 248 ms in that run.

After the timed 8-bit runs, the viewer reconnected to the same desktop,
switched down, up and down again on that connection, reconnected at the
ordinary rate and entered fast mode from there. The checks also covered
fullscreen, resize, the pinned HUD and pointer mapping. Clicking three
quarters across and one quarter down mapped to (1920, 360) and
(2880, 540) on the respective desktops, even with reduced video.

A second, visible SDR browser replayed 240 generated AV1 packets in a loop
for eight seconds per mode. Its video area was 2560 × 1440 device pixels
at DPR 2, so 4K was **downscaled**. It accepted 10-bit AV1 at both sizes.
It drew 113.4 and 53.3 distinct pictures/s and sampled 60.0 and 53.1 at
animation callbacks. Neither reached 95% of the requested rate. This
client replay used the pacing code without the live fallback controller.

The GB10 exposed only a 1080p display without an EDID. Fullscreen backing
store and CSS × DPR checks verify browser geometry. They cannot verify
physical high-refresh scanout, optical latency or HDR. No panel or
speaker measurements were available.

## Network and decoder limits

These link tests used **simulated loopback**. In each 24-second run,
the link started at 160 Mbps with 10 ms each way. Three seconds in,
it fell to the listed speed for four seconds. The host changed the video
while the game kept its full-size render target, desktop and input surface.
Every reduction below is **upscaled**. The first changed picture took
0.68–1.03 s from the start of the drop. The return times start when the
link regained capacity. They end at the first draw at native resolution,
then the first draw back at the original Balanced setting. No manual
restore or reconnect was needed during the timed runs.

| Request and dip | First reduction | Return to native / Balanced, s | Input p95 / max, ms | Max fresh gap / age, ms | Total audio gaps, ms |
| --- | --- | ---: | ---: | ---: | ---: |
| 1440p120 → 24 Mbps | 1080p120 | 1.48 / 3.62 | 70 / 431 | 150 / 445 | 63 |
| 1440p120 → 12 Mbps | 720p120 | 3.48 / 5.38 | 64 / 583 | 143 / 502 | 143 |
| 1440p120 → 8 Mbps | 1080p60 | 1.58 / 3.52 | 72 / 632 | 125 / 542 | 324 |
| 4K60 → 24 Mbps | 1440p60 | 1.68 / 1.68 | 108 / 492 | 193 / 578 | 106 |
| 4K60 → 12 Mbps | 1440p60 | 1.68 / 1.68 | 110 / 709 | 166 / 680 | 364 |
| 4K60 → 8 Mbps | 1080p60 | 3.79 / 5.95 | 103 / 622 | 513 / 479 | 428 |

A steady 24 Mbps link with 20 ms each way had already reduced both
streams before timing began. Over 20 seconds they delivered 119.35
distinct draws/s at 1080p120 and 59.10 at 1440p60. The video payloads
averaged 15.91 and 9.89 Mbps. Simulated refresh sampled 112.70 and
56.30 distinct frames/s. Neither stream delivered the requested detail.
Input p95 was 92 and 119 ms. Neither had a scheduled audio gap.

Three bursts of extra delay at 160 Mbps held both streams at native size
on one connection. At 1440p120 and 4K60 respectively, the longest gaps
were 278 and 277 ms, the oldest pictures were 542 and 557 ms old, and
scheduled sound gaps totalled 451 and 546 ms. A short gap between draws
does not guarantee that the next picture reflects recent input.

Separately, delaying delivery of decoded pictures by 14 or 25 ms per
frame made the player request 1440p60 or 4K30 once on the same socket.
The longest fresh gaps were 134 and 226 ms. Neither run had a scheduled
audio gap. The player checks local decoding and draw times because a
slow game can produce the same low frame rate on a healthy client.

## Reproduce

Follow the [desktop probe setup](DESKTOP-VIDEO.md#repeat-the-controls)
and the [scorer setup](DESKTOP-VIDEO.md#match-originals-to-the-captured-video).
Use a fresh output directory, the matching worker and the existing shared
lock. Run one trial at a time. The probe takes the lock, checks idle
and load, monitors playback and releases it after GPU cleanup. Yield between
trials and on exit 75. Leave the host's services and real sessions alone.

```bash
out=$(mktemp -d)
measure_video() {
    name=$1
    shift
    .venv/bin/python -m tools.launcher.desktop_probe.measure \
        --lock "$LOCK" --wait 600 --out "$out/$name.json" "$@"
}
measure_video hd --height 1080 --fps 120 --seconds 35 --render-fps 149 --vulkan
measure_video qhd --height 1440 --fps 60 --seconds 35 --render-fps 97 --vulkan
measure_video uhd --height 2160 --fps 30 --seconds 35 --render-fps 97 --vulkan
measure_video q --height 1440 --fps 120 --seconds 60 --vulkan --simulate-hz 120 --exercise
measure_video u --height 2160 --fps 60 --seconds 60 --vulkan --simulate-hz 60 --exercise
```

Repeat each control on both checkouts, then reverse the order. Use fresh
names. Pool the second column of `inputs` from the two runs per build
and mode. Use the median and nearest ranks, rounding the rank up, for p95
and p99. Count distinct render serials within each run independently.
See [the report fields](DESKTOP-VIDEO.md#reading-the-report) for the
clocks, counters and exclusions.

For variations, pass the fast size and rate to `measure_video` with
a new name. Retain `--vulkan` and a simulated refresh matching the
target unless noted. Omit `--exercise` except for the resize and
reconnect cases.

- Use `--codec av1` for 8-bit only, `--codec h264` for H.264 only,
  `--reject-fast` for the ordinary hardware retry or `--cpu` for
  software encoding. Use `--exercise` with each for reconnect and input.
  Only the 8-bit case uses `--simulate-hz` here. For the software canvas
  omit the codec and failure flags, `--exercise`, `--simulate-hz` and
  `--vulkan`.
- Use `--simulate-decode-ms 14` at 1440p120 or `25` at 4K60. After
  three seconds a test wrapper serializes delivery of full-size decoder
  outputs. `packet_to_output_ms` still ends at the actual callback.
  The synthetic wait appears in `output_to_canvas_ms`. It models a
  backlog without changing the encoded pictures.
- Use `--link-mbps 24 --delay-ms 20` for a constrained loopback link.
  Separately, use `--dip 12 --auto-restore --seconds 24` for a four-second
  bandwidth drop, or `--delay-bursts --seconds 19` for 160, 245 and 180 ms
  of extra delay in **each** direction. Each burst starts four seconds
  after the last one ends and lasts 50 ms longer than the extra delay.
  Both tests default to 160 Mbps with 10 ms one way. Inspect `modes`,
  `delay_bursts`, `drop_at`, `recover_at` and `streams`.
- For the emulated display checks, add `--exercise` with
  `--display-height 2160 --dpr 2` at 1440p or
  `--display-height 1440 --dpr 1.25` at 4K.
- Use `--quality economy`, `high` or `ultra` for the other budgets.
  Use `--link-mbps 61 --delay-ms 10 --tempest` at 1440p120 or 71 Mbps at
  4K60 for the Balanced link checks. For Economy set 32 or 41 Mbps.
- Add `--tempest` for the heavier shader. For a separate contention run,
  pass `--load` with the path to the [built CUDA load](VM-GAMES.md#measure-gpu-contention).

```bash
score_video() {
    name=$1
    shift
    .venv/bin/python -m tools.launcher.desktop_probe.compare \
        --lock "$LOCK" --wait 600 --scorer "$VMAF_FFMPEG" --out "$out/$name" "$@"
}
score_video native --height 1440 --fps 120 --mbps 48 --tempest
score_video smaller --height 1440 --fps 120 --mbps 48 --tempest --upscale
```

Repeat at 2160, 60 and 56 respectively. Change `--mbps` for the other
tiers. With `--upscale`, use 30 and 18 Mbps for the two 1080p Balanced
controls. Compare `worst.png`, `motion.png` and the per-frame values in
`metrics.json`. For the live comparison, omit `--exercise` and add
`--clip "$out/live.ivf"` to a measurement named `live`. Pass the same
height, frame rate and target Mbps with `--clip "$out/live.ivf"` in place
of `--tempest` when scoring. Keep the matching JSON beside the clip.

## Rollback

To stop using a fast rate, apply the ordinary rate in Stream settings.
The desktop and the running game can stay open. A code rollback can
revert the launcher change without migrating account data or changing the
worker. Older players ignore the separate browser preference.
