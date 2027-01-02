# Virtax VM game measurements

These tests used an NVIDIA GB10 running Ubuntu 24.04 on ARM64, with Chromium 161 on the same machine. Both games ran in real, disposable VMs. The desktop library, personal accounts and controller hardware were outside the tests.

Use the [benchmark commands and timing definitions](VM-GAMES.md#measure-performance) to repeat the player tests on a prepared host. Time to first picture, time to first response and response during play measure different parts of the experience.

The [library measurements](LIBRARY-TESTS.md) cover finding games, reaching the player and recovering sessions. They separate simulated browser timings from a real Slipstream smoke check.

## Picture quality

Measured on 1 January 2027 against the build before the change, with balanced
settings. Both built-in games stream sharper pictures:

- Slipstream renders and streams 1920 × 1080 instead of 1280 × 720. The
  worker hands over NV12 pictures. The earlier RGB path reached only 75 fps at
  this size.
- AV1 uses 10 bits when the browser can decode them. Both codecs spend more
  encoder effort on each frame and send a keyframe only when a stream starts.
  The regular keyframes used to take bits from the frames around them.
- A browser with a GPU scales the picture to the exact pixels of the display
  with a better filter. Software browsers keep the cheaper scaling.

### Encoder settings

We replayed lossless 1080p clips through the production FFmpeg arguments at
the real frame rate and compared each decoded frame with its source. VMAF NEG
is a 0 to 100 score that does not reward sharpening. The last column is the
worst 1% of frames, where a viewer sees blur or blocks.

| Clip and codec | Video | Mean VMAF NEG | Worst 1% VMAF NEG |
| --- | ---: | ---: | ---: |
| First-person movement, AV1 60 | 18 Mbps | 96.2 → 96.9 | 91.2 → 93.3 |
| First-person movement, AV1 60 | 10 Mbps | 93.5 → 94.7 | 85.7 → 90.2 |
| Moving menu and text, AV1 60 | 18 Mbps | 98.0 → 98.2 | 94.0 → 94.4 |
| Moving menu and text, AV1 60 | 10 Mbps | 97.5 → 98.0 | 88.1 → 92.1 |
| First-person movement, H.264 60 | 18 Mbps | 95.4 → 95.9 | 81.3 → 88.3 |
| Slipstream canyon, AV1 120 | 30 Mbps | 99.9 → 100.0 | 97.8 → 98.2 |
| Range, AV1 120 | 30 Mbps | 98.2 → 98.3 | 96.9 → 97.0 |

The gain is largest at low bitrates and in the worst frames. At 30 Mbps both
builds are already close to the source. Range's PSNR there fell from 59.8 to
59.0 dB, far above a visible difference. The extra effort adds up to 1 ms of
mean encoding time per frame.

**Resolution matters more than the encoder for Slipstream.** A lossless 720p
picture stretched to 1080p scores VMAF 73.9 against the same scene drawn at
1080p. The 1080p stream scores above 91 even at 8 Mbps.

### Cost during play

Each row has six runs per build in real VMs, alternating between builds.
Chromium decoded in software on the same machine. Values are medians over the
runs. Input runs from a synthetic key event to the canvas draw.

| Stream | Picture | Median input (ms) | p95 input (ms) | Received video (Mbps) |
| --- | --- | ---: | ---: | ---: |
| Range, AV1 120 | 1080p | 21.2 → 17.2 | 27.0 → 24.6 | 29.3 → 17.8 |
| Range, AV1 60 | 1080p | 30.3 → 28.7 | 39.9 → 38.8 | 16.0 → 10.1 |
| Range, H.264 120 | 1080p | 16.9 → 17.4 | 25.1 → 25.3 | 22.6 → 25.0 |
| Slipstream, AV1 120 | 720p → 1080p | 17.8 → 24.6 | 23.6 → 30.4 | 14.1 → 31.0 |
| Slipstream, AV1 60 | 720p → 1080p | 24.0 → 29.2 | 32.6 → 34.6 | 8.0 → 17.8 |
| Slipstream, H.264 120 | 720p | 20.1 → 23.9 | 24.1 → 26.6 | 14.4 → 31.1 |
| Slipstream, H.264 60 | 720p → 1080p | 25.8 → 30.3 | 33.4 → 34.5 | 8.4 → 18.4 |

Every run held its target frame rate without lowering the quality. Range
responds faster with AV1 and about as fast with H.264. Its AV1 stream is 37 to
39% smaller. **Slipstream
pays for 2.25 times as many pixels** with 4 to 7 ms more median latency and about
twice the bandwidth. Choose Economy on a slower connection. The [capacity
results](CAPACITY-RESULTS.md#with-the-sharper-picture) show the effect with
several players. The sections below predate this change.

## Startup and input latency

Tested on 31 December 2026 with the [dedicated Range runtime](../../tools/windows/RANGE.md), balanced AV1 and a 120 fps target. Vector Range ran at 1080p and Slipstream at 720p. The targets apply to medians. Lower times are better. Each GPU load ran in both orders on each build. We reran the original build under the same test conditions. The earlier results at the end of this report used a different mix of background activity.

| Measurement | Before | After | Reduction | Target | Samples before / after |
| --- | ---: | ---: | ---: | ---: | ---: |
| Range input under GPU load | 46.6 ms | 25.5 ms | 45% | 35.0 ms | 704 / 704 |
| Range on demand to first picture | 6.78 s | 2.59 s | 62% | 3.00 s | 4 / 8 |
| Preloaded Range to first response | 66.3 ms | 40.4 ms | 39% | 50.0 ms | 5 / 10 |
| Preloaded Slipstream to first response | 66.0 ms | 40.3 ms | 39% | 50.0 ms | 5 / 10 |

The first row counts individual key presses and releases. The other rows count game launches. An on-demand launch starts a private worker and boots a new VM from a read-only disk. Installing the runtime and preparing that disk are separate one-time steps. **Keep ready** starts the VM before Play. Only a verified picture from that unplayed VM can be used for the opening.

### From Play to a visible change

Chromium presses Space on the opening picture and waits for the game to react. The benchmark reads the lamps on the Range score bar from the decoded video. Slipstream reports boost with the matching game frame. A response requires a new decoded picture. These local times exclude physical input, display scanout and internet delay.

| Game and state | Median first picture | Median first response | Slowest first response | Trials below target |
| --- | ---: | ---: | ---: | ---: |
| Range on demand | 2.59 s | 2.61 s | 2.69 s | 8 of 8 |
| Range ready | 23.0 ms | 40.4 ms | 54.5 ms | 9 of 10 |
| Slipstream ready | 21.9 ms | 40.3 ms | 53.4 ms | 8 of 10 |

The 3 s target applies to the on-demand picture. The slowest such picture took 2.67 s. The 50 ms target for each preloaded game applies to the first visible input response. Every trial also had to show a response to releasing Space.

Range runs its x86-64 Windows executable under ARM64 Wine and FEX. Its private worker sets up the virtual network in one batch, boots directly from the prepared game disk and checks for the guest and display earlier. The guest starts its display and audio together. Imported Windows games still use the standard Box64 runtime.

The browser prepares its decoder while claiming the VM. Range can wait briefly for a frame that includes the first input. Slipstream wakes on the first control and tells the capture process when play begins. A timeout keeps video moving even if the player presses nothing.

### Range competing with a second CUDA job

The [contention test](VM-GAMES.md#measure-gpu-contention) used four CUDA workloads. Each size ran twice per build, with 88 timed inputs per VM. The browser tracked the rendered game and the competing job counted completed kernels. The table reports median GPU utilization and input times alongside mean throughput. Compare rates only within a row.

| Work per kernel × batch | GPU busy after | Input before → after | CUDA kernels/s before → after |
| --- | ---: | ---: | ---: |
| 2,500 × 4 | 92.5% | 44.6 ms → 24.8 ms | 1012.9 → 1078.5 |
| 5,000 × 6 | 94% | 46.8 ms → 25.1 ms | 519.0 → 545.0 |
| 11,000 × 5 | 94.5% | 47.5 ms → 26.7 ms | 238.2 → 239.9 |
| 17,500 × 4 | 95% | 47.0 ms → 26.4 ms | 148.4 → 156.8 |

The 95th percentile fell from **55.2 ms to 34.1 ms**. On the new build, 687 of 704 inputs took less than 35 ms, up from 0 of 704. The number taking 50 ms or more fell from 165 to 1. The slowest new sample took 56.9 ms.

Median frame rate rose from 87.1 to 120.0 fps. The game copies the completed D3D11 target into guest RAM. The encoder takes the newest intact frame, avoiding a second GPU presentation through the desktop.

The competing job completed 0.7% to 6.5% more kernels per second, depending on the workload. The host was shared. The monitor saw an extra GPU context during much of the reverse run. Context counts alone cannot establish how much work ran in parallel, so the exact throughput differences may vary. Results include both orders and all input samples.

A separate 1080p120 AV1 check read the game's frame counter and eight colour patches back from Chromium. After 15 startup frames, it measured 119.5 distinct frames per second at idle and 119.7 under the 11,000 × 5 load. Across 862 sampled frames, Chromium saw 0 repeats and 0 skipped frame numbers. The largest colour channel error was 3 out of 255.

To check for an effect from the test order, the development runs alternated in four groups, original → candidate → candidate → original. The candidate measured 24.9 ms median and 33.1 ms at the 95th percentile across 704 changes. The comparison above uses only the installed build for the after column.

### Playback after startup

| Game | Stream | Runs | Key changes | Median fps | Median input | 95th percentile |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Range | AV1 60 | 5 | 210 | 60.0 | 31.2 ms | 40.8 ms |
| Range | AV1 120 | 10 | 420 | 120.1 | 23.1 ms | 28.1 ms |
| Range | H.264 120 | 5 | 210 | 119.9 | 21.9 ms | 42.2 ms |
| Slipstream | AV1 60 | 5 | 210 | 60.0 | 24.4 ms | 32.6 ms |
| Slipstream | AV1 120 | 10 | 420 | 120.0 | 17.4 ms | 23.9 ms |
| Slipstream | H.264 120 | 5 | 210 | 120.0 | 20.7 ms | 24.7 ms |

Across all 56 launches in the final comparison, including on-demand and loaded runs, Chromium recorded 2,512 timed key changes, 0 reconnects and 0 automatic video adjustments. H.264 trials simulated a browser that could not decode AV1. Each of the 40 preloaded trials in this table also paused and resumed the same VM.

### Simulated network

In four extra trials, a loopback relay limited each direction to 100 Mbps and added 40 ms of delay each way. Both games ran twice with **Keep ready**, AV1 and a 120 fps target. The first response includes the round trip to open the game and the round trip for the first key press. During play, input needs only one round trip.

| Game | Play to picture | Play to first response | Median input | Input 95th percentile | Resume to picture |
| --- | ---: | ---: | ---: | ---: | ---: |
| Range | 104.7 ms | 212.1 ms | 103.9 ms | 113.6 ms | 111.6 ms |
| Slipstream | 103.0 ms | 207.7 ms | 101.1 ms | 106.2 ms | 106.9 ms |

All four sessions resumed and accepted five manual video changes each without a reconnect. These samples are separate from the local targets. The relay simulates bandwidth and delay. Real internet routes, wireless interference and physical devices can add more latency.

### Sustained play over a changing link

Wi-Fi can hold every packet for a moment and then deliver them all together. The player used to treat any hold of about 0.2 s as a slow link and restart with a smaller picture. It now waits for up to 0.7 s and looks at how the queued frames return. A fast burst keeps the same stream. A trickle still reduces quality at once.

These runs last 45 seconds with constant steering, shooting and timed key presses, using AV1 at a 120 fps target. The first pair of columns uses a loopback link of 60 Mbps with a hold of 120 to 260 ms roughly every 8 seconds. Slipstream uses two other series of holds. Values are medians.

| Longer Wi-Fi holds | Range before | Range after | Slipstream before | Slipstream after |
| --- | ---: | ---: | ---: | ---: |
| Runs | 3 | 6 | 2 | 2 |
| Pictures per second | 82.0 | 117.7 | 85.8 | 117.9 |
| Longest gap between pictures | 403 ms | 242 ms | 376 ms | 248 ms |
| Frozen time per minute | 3.8 s | 1.3 s | 2.7 s | 1.1 s |
| Video changes per run | 7 to 8 | 0 in 5 runs, 5 in 1 | 5 | 0 |
| Video rate | 12.9 Mbps | 28.8 Mbps | 7.6 Mbps | 13.9 Mbps |
| Input, median | 57 ms | 50 ms | 49 ms | 48 ms |
| Input, 99th percentile | 535 ms | 175 ms | 409 ms | 174 ms |

The remaining gap is the hold itself. No picture can arrive during it. One of the six Range runs started on a reduced stream and never had the full rate at a hold. That did not happen again in the next five runs and the cause is unknown. The Range runs were on different builds hours apart on a shared host, so treat the change in median input as noise.

Real drops in speed gained less from that change. Each row compares three Range runs per build.

| Link | Frozen time per minute | Longest gap | Input, 99th percentile |
| --- | ---: | ---: | ---: |
| 80 Mbps, 12 Mbps for 4 of every 20 s | 1.44 → 1.16 s | 397 → 368 ms | 440 → 277 ms |
| 80 Mbps, 2 Mbps for 6 of every 22 s | 2.70 → 2.82 s | 135 → 136 ms | 529 → 939 ms |
| Unlimited loopback | 0 → 0 s | 17 → 24 ms | 41 → 42 ms |

A later change removes most of the pause at 12 Mbps. Old video kept trickling in for about 0.7 s before the player reacted, and then the next encoder started from cold. Seven slow frames out of eight now start the smaller stream while the old one still plays. These medians compare the build before that change with the current one.

| Drops to 12 Mbps, Range | Runs | Pictures per second | Frozen time per minute | Longest gap | Input, 99th percentile |
| --- | ---: | ---: | ---: | ---: | ---: |
| AV1 | 6 / 4 | 115.4 → 117.8 | 1.22 → 0.27 s | 390 → 72 ms | 358 → 146 ms |
| H.264 | 2 / 2 | 116.0 → 118.0 | 1.15 → 0.26 s | 377 → 61 ms | 318 → 133 ms |

Slipstream already switched without a long pause and did not change, at 52 to 56 ms. Results for Wi-Fi holds, a link just above the video rate, falls to 2 Mbps and the local link also stayed level. At the time, routes with a long round trip kept the slower check, because the sender's own limit there can look like a slow link.

Ten more Range runs, with two drops each, found the limit of that result. Eight again had a longest gap of 72 to 74 ms. In the other two, one on each of two builds, one of the drops still paused for 343 or 381 ms.

The check meant to spare long routes sometimes blocked the early switch on this 30 ms route too. Its cutoff fell in the middle of normal readings. The sender now leaves out its own pauses instead, so the length of the route no longer matters. In 12 alternating runs per build, 2 of 24 drops paused for 373 and 380 ms before this change and none of 24 after, when the longest gap was 74 ms. In 12 further traced runs the old check would have blocked the first attempt at 12 of 22 early switches. One of their 24 drops still paused for 314 ms while the host was busier.

Traced replays explain that last pause. The player had already chosen the smaller stream, but the old one reached its limit of 170 ms before the next encoder was ready, which takes about 340 ms. While old pictures keep arriving, they may now be up to 0.5 s late until the smaller stream takes over. A link which stops delivering still reaches the old limit.

With the previous encoder settings, 13 of 30 replays with one early drop to 12 Mbps paused for 273 to 300 ms before this change and none of 30 after. The [sharper pictures](#picture-quality) came out while this was being tested. They also removed the regular keyframes, and that drop no longer pauses on either build. These replays use the current encoder settings and compare the build without and with this change.

| One early drop | Runs | Replays with a pause over 150 ms | Longest gap, median | Input, 99th percentile |
| --- | ---: | ---: | ---: | ---: |
| To 14 Mbps, 60 ms round trip | 8 / 8 | 8 → 0 | 327 → 96 ms | 509 → 208 ms |
| To 14 Mbps, 30 ms round trip | 8 / 8 | 0 → 0 | 65 → 70 ms | 134 → 121 ms |
| To 12 Mbps, 30 ms round trip | 15 / 15 | 0 → 0 | 68 → 69 ms | 139 → 143 ms |
| To 11 Mbps, 30 ms round trip | 8 / 8 | 0 → 0 | 70 → 70 ms | 155 → 165 ms |
| To 9 or 10 Mbps, 30 ms round trip | 16 / 16 | 16 → 16 | 307 to 319 → 307 to 316 ms | 183 to 210 → 182 to 207 ms |

At 9 or 10 Mbps the old stream still reached its limit before the player noticed the drop, because eight frames take longer than that to arrive. Four slow frames in a row are now enough if they took at least 90 ms together. These runs compare the build without and with that change, again with one early drop and a 30 ms round trip.

| Drop | Source | Runs | Runs with a pause over 150 ms | Longest gap, median | Input, 99th percentile |
| --- | --- | ---: | ---: | ---: | ---: |
| To 10 Mbps | Replay | 4 / 4 | 4 → 0 | 323 → 72 ms | 209 → 202 ms |
| To 9 Mbps | Replay | 4 / 4 | 4 → 0 | 312 → 79 ms | 213 → 230 ms |
| To 8 Mbps | Replay | 4 / 4 | 4 → 0 | 307 → 74 ms | 507 → 254 ms |
| To 6 Mbps | Replay | 4 / 4 | 4 → 4 | 277 → 279 ms | 506 → 504 ms |
| To 9 Mbps | Slipstream VM, AV1 | 3 / 3 | 3 → 0 | 370 → 66 ms | 465 → 155 ms |
| To 9 Mbps | Range VM, H.264 | 2 / 2 | 2 → 0 | 356 → 68 ms | 478 → 201 ms |
| To 8, 9 or 10 Mbps | Range VM, AV1 | 12 / 12 | 0 → 0 | 85 → 85 ms | 176 → 154 ms |

Range with AV1 sends about 18 Mbps before the drop, so it never built up a long queue. Nothing improved there. With that rule, 14 replays of Wi-Fi holds and steady links and 7 VM runs never changed the picture size.

At 6 Mbps four frames already take too long. Three are now enough if each took at least 30 ms, which a single hold cannot imitate. Accepting any three slow frames was worse. It took one short Wi-Fi hold for a slow link. All 4 replays of a drop to 6 Mbps without this rule paused for about 278 ms. None of 7 with it paused for more than 92 ms. In three Slipstream VM runs per build, the longest gap fell from 273, 296 and 318 ms to 73, 74 and 153 ms. Range with AV1 stayed at about 100 ms.

The same replays showed that some holds still restarted the stream and froze it for about 0.5 s. Wi-Fi had released the waiting frames in two bursts about 35 ms apart, and the limit passed between them. The sender took the first burst for a slow trickle. Several frames that arrive at once now count as the start of a burst. On six patterns of frequent holds, 6 of 24 replays restarted before this change and none of 24 after. In Slipstream VM runs it was 1 of 8 before and none of 8 after.

Drops to 5 Mbps still pause for about 0.2 s, and some drops to 4 Mbps for 0.4 s. A frame then takes 50 to 60 ms, so the limit passes after only a few.

Older replay results above used clips with the previous encoder settings. The replay now records new clips whenever those settings change.

After a stall, the sender measures how fast the last frames arrived and picks a size that fits. It used to count its own pauses as slow delivery. On a route with 136 ms of added delay, a 15 Mbps link could measure as 3.6 Mbps and fall to 540p. It now counts only the time frames were on the way. Traces of the Slipstream H.264 network test showed 540p or lower at 9 or 12 Mbps in 2 of 8 runs before and 0 of 8 after.

The fall to 2 Mbps is no better in a VM. Each one still leaves roughly a second of old video to drain. The last column there depends on one or two key presses per run which happened to fall in that second. Three earlier pairs of runs showed the same delay in both builds.

The next encoder now starts while the stalled one exits. Uncompressed sound also gives way when it would use most of a collapsed link. The [replay](#repeat-the-sustained-tests) plays recorded video with a constant tone and tests sound without a VM. Falls to 2 Mbps previously disconnected the player four times per run and now never do. After a hold, sound that has fallen behind the picture now catches up at 1.5% faster playback.

The table compares sound before all of these changes with the current build, as medians of three alternating replays each.

| Link | Silence per minute | Gaps per minute | Longest gap |
| --- | ---: | ---: | ---: |
| Drops to 12 Mbps | 520 → 205 ms | 38.5 → 6.9 | 33 → 48 ms |
| One early drop to 12 Mbps | 298 → 150 ms | 19.2 → 4.1 | 33 → 48 ms |
| Falls to 2 Mbps | 9.79 → 2.42 s | 338 → 18 | 741 → 265 ms |
| Short Wi-Fi holds, 30 to 90 ms | 111 → 99 ms | 5.5 → 2.7 | 65 → 64 ms |
| Longer Wi-Fi holds | 958 → 817 ms | 15.1 → 6.9 | 221 → 211 ms |

An earlier version of this report said that total silence rose on drops to 12 Mbps. The early switch has since reversed that. Gaps there are fewer but the longest is 15 ms longer.

Some early H.264 replays stopped for about 6 seconds. The replay tool was recording a missing clip during play. It now records every clip first, and 12 H.264 runs in VMs never stopped that way. All links here are simulated on one machine. They do not reproduce packet loss, a radio or a phone's decoder.

### Game frame rate on the host desktop

See the [desktop controls](DESKTOP-VIDEO.md) for render-to-browser timings at 1080p120, 1440p60 and 4K30.

Games in VMs report each new picture to the encoder. On the host desktop, FFmpeg copies the screen on its own timer instead. A test program drew numbered 1080p pictures on a private Xvfb display at a fixed rate. The launcher's 1080p60 balanced AV1 command captured them, and the decoded numbers show which pictures were new and how old each was when its video packet left the encoder. Each row covers four runs of 9 to 17 seconds.

| Game frame rate | Repeated pictures per minute | Age when sent, median of each run |
| --- | ---: | ---: |
| 59.94 | 57 to 89 | 11 to 14 ms |
| 60 | 0, 0, 0 and 314 | 5 to 18 ms |
| 60.5 | 84 to 98 | 10 ms |
| 75 | 0 | 8 to 9 ms |
| 120 | 0 | 7 to 9 ms |
| 144 | 0 | 5 to 6 ms |
| 240 | 0 | 3 to 5 ms |

At exactly 60 fps the result depends on when the game happens to draw within each capture interval. Above that, every picture is new. The program does not load the GPU, and a real game which fully occupies it can respond later. The times leave out the network, the browser and input.

A prototype which captured after each new picture removed the repeats at 59.94, 60 and 60.5 fps. From 120 fps it sent pictures 2 to 4 ms later and less evenly than the timer, so it was left out.

The same setup showed that 90 and 120 fps host desktop streams received almost no video data. FFmpeg took the capture's microsecond clock for its frame rate, so NVENC divided the bitrate by a million frames a second. The capture now states its rate. With a detailed moving picture, 120 fps went from about 0.6 to 33 Mbps on Balanced (30 Mbps) and to 51 Mbps on High (48 Mbps). Pictures still left the encoder after about 5 ms. Streams at 30 and 60 fps and games in VMs were not affected.

### Slow links on the host desktop

Host desktop streams now lower and restore their video the way VM streams do. Before, a drop in speed stopped the picture for about half a second while a new encoder started. The stream then ran at 30 fps until it ended, even after the link recovered. Now it keeps the frame rate, lowers quality or picture size, and climbs back.

The next encoder starts while the old one still plays. A screen capture can't wait for a request like a VM's, so FFmpeg is paused once it is ready. It continues at the switch with a new keyframe. In 120 checks over AV1 and 10-bit AV1 at 30 to 120 fps and H.264 at 30 and 60 fps, the first picture shown was always captured after the pause.

A program drawing a detailed moving picture at 144 fps on a private Xvfb display was streamed at 1080p60 High in AV1 through the library's service and browser player. All of it ran on one machine with simulated links. Each run lasted about 20 seconds, and the desktop session program itself was not part of the test.

| Link | Runs | Longest gap, median | Worst run | Average frame rate |
| --- | ---: | ---: | ---: | ---: |
| One early drop to 12 Mbps | 6 / 8 | 492 → 114 ms | 514 → 511 ms | 38 → 58 fps |
| A late drop to 12 Mbps | 2 / 8 | 471 → 79 ms | 471 → 119 ms | 40 → 58 fps |
| Longer Wi-Fi holds | 6 / 8 | 488 → 247 ms | 496 → 254 ms | 58 → 60 fps |
| Short Wi-Fi holds | 2 / 4 | 98 → 96 ms | 99 → 100 ms | 60 → 60 fps |

One of the 16 runs with a drop still froze for about 0.5 s, because the old stream reached its limit before the player noticed the drop. Key presses during a drop still took up to 0.8 s to show, as the old video had to arrive first. A fall to 2 Mbps paused for about 0.3 s. On a steady link nothing changed the picture size.

The longer Wi-Fi holds used to restart 5 of 6 streams. The link had recovered and was clearing the waiting pictures faster than new ones came, but not fast enough for the sender, which took it for a slow link. The sender now carries on while the queue shrinks steadily. None of the 8 runs restarted. This rule applies to VM streams too. In 12 replays at 120 fps with holds and drops, one longer hold still restarted the stream.

The first version of this change left streams at 90 and 120 fps with a flaw of their own. The capture counted pictures instead of using the clock, so it kept everything that piled up during the 0.3 s NVENC takes to start. A 120 fps stream opened with about 19 pictures in 50 ms and 117 Mbps over its first quarter second, and every change of quality did the same. Each picture now gets its real capture time back, and FFmpeg drops the pile as it does at 60 fps. That leaves 8 pictures and 59 Mbps, with the same steady rate. Changes to 90 and 120 fps can now also start early. These are four alternating runs per build at 1080p120 High, with the program drawing at 240 fps.

| Link at 120 fps | Longest gap, median | Worst run | Average frame rate |
| --- | ---: | ---: | ---: |
| No simulated link | 18 → 18 ms | 26 → 22 ms | 120 → 120 fps |
| Steady 100 Mbps, 40 ms round trip | 495 → 58 ms | 510 → 456 ms | 111 → 119 fps |
| One early drop to 12 Mbps | 488 → 118 ms | 542 → 450 ms | 99 → 113 fps |

On the steady link, all four earlier runs lowered their quality at least twice. Now two runs never did, and the other two still did after 5 and 10 seconds. The cause of those is not known.

### Repeat the sustained tests

```bash
mkdir -p .build/measurements
.venv/bin/python -m tools.launcher.vm_sustain --game range --links rough dip cliff local --runs 3 \
    --out .build/measurements/sustain-range.json
.venv/bin/python -m tools.launcher.vm_sustain --game slipstream --links rough --runs 3 \
    --out .build/measurements/sustain-slipstream.json
.venv/bin/python -m tools.launcher.stream_replay --links local wifi dip cliff --runs 3 \
    --out .build/measurements/sustain-replay.json
```

### Repeat the current comparison

Use a [prepared, idle host](VM-GAMES.md#prepare-a-host). The [two contention commands](VM-GAMES.md#measure-gpu-contention) run the load sizes in opposite orders. Run these other measurements one at a time in the application checkout. Each command writes its individual timings and summary to a separate JSON file.

```bash
mkdir -p .build/measurements
results=$(mktemp -d .build/measurements/launch-XXXXXXXX)
measure_launch() {
    local label=$1
    shift
    .venv/bin/python -m tools.launcher.vm_bench --quality balanced --out "$results/$label.json" "$@"
}
measure_launch cold --game range --fps 120 --once --runs 8 --samples 16
for game in range slipstream; do
    measure_launch "$game" --game "$game" --fps 120 --runs 10 --samples 42 --resume
    measure_launch "$game-60" --game "$game" --fps 60 --runs 5 --samples 42 --resume
    measure_launch "$game-avc" --game "$game" --fps 120 --h264 --runs 5 --samples 42 --resume
    measure_launch "$game-link" --game "$game" --fps 120 --mbps 100 --delay 40 --runs 2 --samples 32 --resume --switch
done
```

## Shared shader starts

[Shared shader starts](VM-GAMES.md#share-shader-discoveries) prepare Slipstream's two optional effects in a clean VM snapshot before the next player arrives. These results come from real VMs on the GB10 on 31 December 2026 and 1 January 2027. Players were scripted. They held boost at 120 fps through the game's own control tunnel, without a browser or a network link. The guest timed its own frames.

### Three players in a row

Alice meets the aurora. Bob starts from a snapshot prepared for it and then meets the storm. Carol starts from a snapshot prepared for both. In the control group the same players flew the same course from the startup-only snapshot and nobody contributed.

| Player | Slowest frame, sharing | Frames over 50 ms | Slowest frame, control | Frames over 50 ms |
| --- | ---: | ---: | ---: | ---: |
| Alice | 284.3 ms | 1 | 275.2 ms | 1 |
| Bob | 308.5 ms | 1 | 286.2 ms | 2 |
| Carol | 10.5 ms | 0 | 285.0 ms | 2 |

Every player started with zero gates and time. Carol's guest compiled nothing during play. Carol had control after 1.52 s, and after 1.55 s in the control group. The 99th percentile stayed between 9.0 and 9.4 ms for everyone, because two slow frames in about 2,000 do not reach it. The gain is two missing freezes of about a quarter of a second. It is not a higher frame rate.

Each build took 8 to 9 s, its two test forks about 4 s and publication 0.2 s. Alice's discovery was ready for Bob 12.9 s after they met the aurora. Bob's took 116 s because the builder waited for its turn on the shared GPU. A generation uses about 0.85 GB of disk.

Two forks of one snapshot ran at the same time on separate networks without internet. They had different names, addresses, random bytes and UUIDs. A random marker written to one fork's memory and disk was found only there. It was absent from the sibling, the files staged for both, the shared generation and a later fork.

### What the fork adds

Each row is the median of six new workers, in random order within a block. Time to first control starts before the private worker does and ends when a frame which includes the first input is on the guest's monitor. These starts used no driver cache. All 72 starts in this section showed the same opening frame, byte for byte, and none failed.

| Start | Effects prepared | First control | Slowest frame | Frames over 33 / 50 ms | Private files |
| --- | --- | ---: | ---: | ---: | ---: |
| Cold boot | No | 3.76 s | 292.6 ms | 2 / 2 | 982 MiB |
| Cold boot | Yes | 4.56 s | 9.9 ms | 0 / 0 | 983 MiB |
| Warmed disk copy | No | 2.37 s | 253.4 ms | 2 / 2 | 1373 MiB |
| Warmed disk copy | Yes | 2.81 s | 10.0 ms | 0 / 0 | 1373 MiB |
| VM fork, startup only | No | 1.87 s | 277.7 ms | 2 / 2 | 1740 MiB |
| **VM fork, shared effects** | Yes | **2.49 s** | **10.3 ms** | **0 / 0** | 1763 MiB |

- **Preparing the effects removes the freezes.** It works the same way in a fork, a cold boot or a disk copy.
- **Forking saves startup time.** With the same effects prepared, a fork was 2.1 s faster than a cold boot and 0.3 s faster than a warmed disk.
- **It has costs.** Preparing two effects added 0.6 s to a fork's start, because the host compiles them again while it replays the snapshot. The [driver cache](#the-drivers-cache) removes this cost. A fork also has the largest private files. They include all 384 MiB of guest memory and are full copies. Resident memory outside those files was 128 to 142 MiB per worker for every start.

The warmed disk holds Mesa's own shader cache from a builder which drew both effects. That cache alone did not prevent the freezes.

### The driver's cache

An ordinary worker keeps no NVIDIA shader files. We repeated all six starts with a private copy of a cache filled by a clean, unattended VM which had drawn both effects.

| Start | Effects prepared | First control | Slowest frame |
| --- | --- | ---: | ---: |
| Cold boot | No | 3.50 s | 62.8 ms |
| Cold boot | Yes | 3.59 s | 9.9 ms |
| Warmed disk copy | No | 2.34 s | 257.7 ms |
| Warmed disk copy | Yes | 2.85 s | 10.0 ms |
| VM fork, startup only | No | 1.53 s | 68.9 ms |
| VM fork, shared effects | Yes | 1.60 s | 10.4 ms |

A filled driver cache shortens a freeze but leaves it over 50 ms, so it does not replace preparing the effects. It does speed up a prepared fork.

A shared start therefore includes the cache its own builder filled, about 0.3 MB. A second run compared forks with and without it.

| VM fork | Driver cache | First control, median | Range | Starts |
| --- | --- | ---: | ---: | ---: |
| Startup only | None | 1.92 s | 1.84 to 2.00 s | 6 |
| Startup only | Shipped with the start | 1.56 s | 1.48 to 1.70 s | 6 |
| Shared effects | None | 2.52 s | 2.49 to 2.60 s | 6 |
| **Shared effects** | Shipped with the start | **1.53 s** | 1.46 to 1.60 s | 6 |

With its cache, a start prepared for both effects opens as quickly as one prepared for none. The startup-only cache holds no optional effects, so its freezes stay at about 290 ms.

```sh
.venv/bin/python -m tools.launcher.vm_community_test --out .build/story.json
.venv/bin/python -m tools.launcher.shader_bench --runs 3 --out .build/starts.json
.venv/bin/python -m tools.launcher.vm_shared_browser_test
```

The first two use temporary shared starts. The third plays through an isolated library in Chromium and needs a checkout without shared starts of its own. Add `--lock FILE` if other GPU trials on the host share a lock file.

### Vector Range clean disks

These are fresh boots from a private copy-on-write disk, not VM forks. Scripted players hit ten targets at 120 fps on the [dedicated Range runtime](../../tools/windows/RANGE.md), on 1 January 2027.

| Player | Slowest frame, sharing | Frames over 50 ms | Slowest frame, control | Frames over 50 ms |
| --- | ---: | ---: | ---: | ---: |
| Alice | 300.0 ms | 1 | 315.6 ms | 1 |
| Bob | 454.8 ms | 1 | 400.1 ms | 2 |
| Carol | 10.4 ms | 0 | 376.4 ms | 2 |

A build took 29 to 30 s, its test boots 6 to 7 s and publication 0.2 s. Each discovery was ready 36 to 37 s after the game ended, because the builder ran next. A file written to one player's disk never reached a second running copy, the shared disk or a later copy.

To see which cache matters, we changed one thing at a time. Each row is the median of five new VMs, in random order within a block. The 99th percentile was 9.7 ms in every row.

| Start | DXVK shaders on disk | Pipelines made before play | First control | Slowest frame | Frames over 50 ms |
| --- | --- | --- | ---: | ---: | ---: |
| Ordinary disk | Startup only | Startup only | 2.43 s | 371.4 ms | 2 |
| Shared disk, not prepared | All | Startup only | 2.39 s | 319.2 ms | 2 |
| Ordinary disk, prepared | Startup only | All | 3.10 s | 10.7 ms | 0 |
| **Shared disk** | All | All | **3.01 s** | **10.8 ms** | **0** |

Creating the Vulkan pipelines before play removes the freezes. DXVK's saved shaders alone do not. They shorten a prepared start by only 0.1 s. In this small game, most of the benefit comes from knowing which effects to prepare. Each effect took about as long to draw first on every fresh boot, so no driver cache carried over between VMs. Each worker's processes used about 205 MiB of anonymous memory and 430 to 440 MiB of private files.

```sh
.venv/bin/python -m tools.launcher.range_community_test --out .build/range.json
.venv/bin/python -m tools.launcher.vm_shared_browser_test --game range
```

## Earlier measurements

The following results predate the dedicated runtime and opening-frame changes. They include longer tests of reservations, network changes, switching stream quality and the original Box64 player.

### From the library to a playable game

On 31 December 2026 the player completed 34 launches and 2,000 timed key presses and releases across both games. During the input samples the browser recorded no reconnects or automatic video reductions. The dedicated network tests below deliberately induce both conditions.

| Game | State at Play | First picture | First key response |
| --- | --- | ---: | ---: |
| Vector Range | Start a VM | 6.77 s | 6.80 s |
| Vector Range | Keep ready | 39 ms | 82 ms |
| Slipstream | Start a VM | 2.36 s | 2.38 s |
| Slipstream | Keep ready | 48 ms | 76 ms |

These are medians from a local browser with AV1, balanced quality and a 120 fps target. Each game started three times on demand and six times preloaded. Both paths used the same prepared host files. The benchmark pressed Space on the opening picture and checked the changed indicator in a later game frame. Returning from a short pause took a median 38 ms to the first picture in Range and 25 ms in Slipstream.

#### Leaving the library

In a separate 30-minute test, both games were ready. The player scored in Range, returned to the library and closed the tab. The spare video encoder was released after 60.6 seconds. Slipstream received no input and shut down within one second of the displayed expiry. Range stayed paused without an encoder. A fresh browser opened the same Range session, verified the score on the canvas and received another response. To repeat this check, run `.venv/bin/python -m tools.launcher.vm_idle_test --expiry`.

### During play

| Game | Video target | Measured fps | Key changes | Median input | 95th percentile |
| --- | --- | ---: | ---: | ---: | ---: |
| Vector Range | AV1 60 | 60 | 216 | 30.70 ms | 35.2 ms |
| Vector Range | AV1 120 | 119 | 432 | 25.80 ms | 63.4 ms |
| Vector Range | H.264 120 | 120 | 216 | 24.00 ms | 28.1 ms |
| Slipstream | AV1 60 | 60 | 216 | 24.35 ms | 32.5 ms |
| Slipstream | AV1 120 | 120 | 432 | 21.25 ms | 31.0 ms |
| Slipstream | H.264 120 | 120 | 216 | 20.10 ms | 24.2 ms |

These are local preloaded games at 1080p for Range and 720p for Slipstream. Frame rates are rounded medians of canvas draws per second. Input timing starts at a synthetic key event and ends at the browser draw of the changed frame. A physical controller and monitor add delay. Each H.264 series simulated a browser without AV1 decoding.

**Other work on the GPU matters.** The first three AV1 120 runs of Range delivered a median 92 fps and 51.9 ms input time. The device was at least 80% busy for 18 of 30 one-second samples with the encoder active. The same three runs repeated later delivered 120 fps and 23.9 ms. Both series are in the table. This difference in host load also limits comparisons between codecs.

### With added network delay

A loopback relay limited each direction to 100 Mbps and delayed it by 40 ms. Both games ran two preloaded AV1 trials with a 120 fps target and 64 timed key changes per game.

| Game | Play to picture | Play to first key response | Median input | 95th percentile |
| --- | ---: | ---: | ---: | ---: |
| Vector Range | 120 ms | 230 ms | 106.9 ms | 113.4 ms |
| Slipstream | 135 ms | 238 ms | 100.6 ms | 105.3 ms |

The relay models propagation and bandwidth. It cannot predict a particular home connection, wireless interference, packet loss or a phone's decoder performance.

The [network test](VM-GAMES.md#verify-on-a-prepared-machine) also changed the link during play. Vector Range kept its 1080p target as the added round trip varied from 20 to 136 ms at 100 Mbps. At 2 Mbps with 120 ms of added delay it switched to 360p60 and the in-game response test reported 152 ms. The original target returned automatically 5.31 seconds after bandwidth was restored. All quality changes used one connection. A subsequent forced disconnect resumed the same game with its score intact.

Slipstream also completed this test using H.264. It held 720p120 through the changes in delay, switched to 360p60 at 2 Mbps, and returned to the original target in 3.30 seconds after bandwidth was restored. Its score survived a forced disconnect. To repeat that run, use `.venv/bin/python -m tools.launcher.vm_network_test --game slipstream --h264 --long-link --recover --roam`.

### What preparation buys

**Keep ready** moves guest startup, the first game render and encoder preparation before the click. It reserves memory while the game waits. A click without a reservation can still benefit from the clean disk or checkpoint.

| Experiment | Original | With reuse | Trials per configuration |
| --- | ---: | ---: | ---: |
| Vector Range, prepare a VM from the same clean image | 7.57 s | 6.51 s | 5 |
| Vector Range, memory charged to the test group after preparation | 4.67 GiB | 1.72 GiB | 5 |
| Slipstream, click to picture without a running VM | 4.28 s | 2.39 s | 4 |

All figures are medians. The Range comparison alternated full disk copies and private copy-on-write mappings at 1080p120. Preparation ended with a paused game and a primed AV1 encoder. The memory reading was the Linux control group's `memory.current`, including temporary files. Shared page accounting can vary. This measurement cannot establish total machine memory savings or GPU memory usage.

Three separate copy-on-write boots loaded both DXVK shaders. Disk markers survived pause and resume, were absent on the next boot and left the complete template unchanged. An earlier controlled test started the game from a prepared guest with and without the shader pair. Median time to visible response was 4.34 s with the pair and 4.30 s without it, with three trials each. This small game showed no measurable startup benefit from shader caching alone.

The Slipstream comparison used 720p120 AV1. The first series booted from scratch. The second loaded a clean graphics checkpoint made before any player input. Its initial creation and roughly 0.8 GiB of disk space are separate costs.

### Changing video settings during play

While the new encoder starts, the previous video and the input channel keep running. On a healthy link the player can switch at the next keyframe without waiting for all previous frames to be acknowledged. A stalled stream still waits for delivery measurements before reducing quality.

The test alternated the previous implementation and the new one on the same VMs. Each row covers 20 changes per implementation across both games on a 100 Mbps loopback relay. The two columns for each measure show the previous and new medians in milliseconds.

| Codec and added round trip | Gap between pictures, previous | Gap, new | Longest pause per change, previous | Longest pause, new |
| --- | ---: | ---: | ---: | ---: |
| AV1, 80 ms | 108 | 32 | 108 | 47 |
| H.264, 136 ms | 165 | 37 | 165 | 62 |

The gap spans the last old picture and first new picture. The longest pause includes the following 850 ms to catch any stall after the keyframe. The full time from Apply to the new picture also includes moving video while the encoder starts. Its median fell from 546 to 459 ms for AV1 and from 633 to 542 ms for H.264. All 80 changes kept the original session and connection. The largest H.264 gap rose from 185 to 263 ms, so the median improvement did not extend to every switch.

Switching **games** is a separate operation. With both VMs already available, six switches between the two games took a median 45 ms from selection to picture on loopback and 131 ms across six switches with an extra 80 ms round trip.

### Repeat the earlier player tests with the current build

Run one test at a time. Close other games and release reservations before starting. Set `game=slipstream` to repeat the same series for the other game. The second preloaded AV1 series checks sensitivity to other work on the host.

```bash
game=range
measure_vm_game() {
    .venv/bin/python -m tools.launcher.vm_bench --game "$game" "$@"
}
measure_vm_game --fps 120 --runs 3 --samples 72 --resume --out "$game-local120.json"
measure_vm_game --fps 60 --runs 3 --samples 72 --resume --out "$game-local60.json"
measure_vm_game --fps 120 --h264 --runs 3 --samples 72 --resume --out "$game-avc120.json"
measure_vm_game --fps 120 --once --runs 3 --samples 24 --out "$game-cold.json"
measure_vm_game --fps 120 --mbps 100 --delay 40 --runs 2 --samples 32 --resume --switch --out "$game-link.json"
measure_vm_game --fps 120 --runs 3 --samples 72 --resume --out "$game-repeat120.json"
```

The benchmark records the current implementation. The earlier disk, graphics checkpoint and encoder comparisons above used separate experimental builds. The commands do not change the installed worker or remove existing caches.
