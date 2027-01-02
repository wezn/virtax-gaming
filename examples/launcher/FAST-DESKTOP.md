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
- The browser probes WebCodecs for AV1 Main, level 5.1 High tier at the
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
