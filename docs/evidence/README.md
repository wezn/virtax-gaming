# Measured playtests

[Watch the walkthrough](../demo.mp4) · [Reproduce the installation](../setup.md) · [Follow the restore path](../architecture.md)

These are individual runs on 29 December 2026. The host was ARM64 Linux 6.17.0-1031-nvidia with an NVIDIA GB10 and driver 580.173.02. The guest renderer reported `virgl (NVIDIA GB10/PCIe)`. The player, studio and stream view ran in separate Chromium contexts on the same host. Timings include local scheduling and recording overhead. Network distance, desktop composition, the OBS encoder and physical display latency are outside this measurement.

## Neon Quay at tick 58

[Browser and CLI data](neon/walkthrough.json) · [Exported test](neon/download.json) · [Studio](neon/studio.png) · [Phone viewport](neon/phone.png) · [Stream](neon/diverged.png) · [Patch](neon/patch.png) · [Control](neon/tide.png)

The [browser test](../../tools/walkthrough.py) opened a private studio and a separate read-only view. The creator tried the gate, reset, stirred the water four times and pressed S. The room checked all three copies against the source before the invitation became available.

| Operation | Recorded duration | Measurement |
| --- | --- | --- |
| Capture the shared point | 639 ms | Renderer preflight, worker capture and resulting record check. The VirGL sidecar occupied 97,890,304 bytes. |
| Prepare three seats | 6,071 ms additional | Three sequential restores, including guest and monitor verification. Individual restores took 1,842, 2,115 and 2,102 ms. |
| Join an available seat | 64, 75, 73 ms | Browser navigation to enabled power control, decoded first image and two animation frames over loopback. |
| Act on a seat | 77, 74, 79 ms | Dash click to an animation frame with a new, fully loaded 640-pixel-wide browser image. |
| Capture the viewer’s return | 983 ms | Same capture procedure, now on an already restored guest at tick 81. |
| Open the return for the creator | 2,208 ms | Restore to a separate machine and verify the returned state and original 1280 × 720 monitor. |

The creator waited about **6.71 seconds** for capture and preparation combined. A cold game boot is separate. The browser join figures apply only to the first three prepared seats. A fourth browser waited for a clean replacement. This single local trial gives no guarantee about internet latency or throughput.

The test sent three dashes without waiting for the previous dash to finish. At 55% and 95% the gate held. At 85% the game crossed a closed gate. The creator's screen remained unchanged. A reload recovered the same seat. A retry restored the shared scene. The fourth player received the original frame after a player left. Closing the room revoked the players’ access.

The reviewer restored the return, verified its image and jumped. Replaying the same 85% move from the first snapshot matched the returned frame byte for byte before JPEG encoding. On separate copies the patched rule stopped that dash and clearing the GPU water changed the original dash outcome. The original rule blocked 16 of 19 powers. The patch blocked all 19. The range check calls the native collision loop for each power. The reported power is the one played through the full graphics path on each branch.

The browser downloaded the case, shut down the studio and ran the file through `./ptm check` on a new VM. The build and both original monitor digests matched. To try it with software rendering, run `./ptm check docs/evidence/neon/download.json --preview`. A different renderer can produce different pixels. The exported test tracks the simulation outcome independently.

## Startrail and saved review

[Browser data](kit/walkthrough.json) · [Input trace](kit/inputs.json) · [Source](kit/studio.png) · [Replay](kit/replayed.png) · [Reopened game](kit/reopened.png)

The [second test](../../tools/kit_walkthrough.py) made one move on a randomly generated board before sharing. A viewer played Up, Right, Down, Right and returned their running game. A second viewer followed a different route. The replay and the original return had the same monitor hash at move five.

The operator saved the pair of snapshots (2,996,840,319 bytes together, about 2.79 GiB), stopped the studio and opened the pair in another process. The test continued from the returned position, compared its next state, and verified the route again. The test then deleted its own archive. The repository contains observations and inputs only. It contains no saved machines, worker credentials or invitation URLs.

## Independent worker check

[Raw results](worker/proof.json) · [Case](worker/gate.json) · [Original](worker/original.jpg) · [Patched](worker/patched.jpg) · [Cleared tide](worker/without-tide.jpg)

[The worker test](../../tools/prove.py) ran separately from the movie. It started at tick 18 with zero pulses. Its cold source preparation took 13,143 ms. All three initial monitor hashes and GPU fingerprints matched. The same 85% defect occurred. This earlier tide blocked 15 of 19 powers under the original rule. The patch blocked all 19. After teardown the worker catalog reported zero machines, networks, disks and restore points belonging to this run.

A separate [Caddy test](../../tools/proxy_test.py) exercised the viewer listener over HTTPS and secure WebSockets with a temporary loopback certificate. It checked that private routes were unavailable, played a turn, sent it back, and closed the room. It makes no public DNS, certificate trust or firewall changes.

The [recovery test](../../tools/recovery_test.py) deliberately interrupts a single request in its own adapter after a player has sent a run and left. The queue stays put while another player dashes. The creator can click **Restore seat** to replace the unavailable copy and admit the waiting viewer at the correct frame. The test checks that the earlier return survives and that the studio and player controls fit at nine viewport widths from 320 to 1,440 pixels.

## Reproduce

From a [prepared GPU checkout](../setup.md#2-prepare-the-real-worker), run the following. Give the archive test several GiB of extra temporary storage.

```sh
.venv/bin/python -m playwright install chromium --only-shell
./ptm prove --out .build/proof
.venv/bin/python -m tools.walkthrough
.venv/bin/python -m tools.kit_walkthrough --archive
.venv/bin/python -m tools.recovery_test --hardware
.venv/bin/python -m tools.proxy_test --hardware   # requires Caddy and OpenSSL
```

To record fresh footage, the two capture commands run the browser tests including the archive round trip. The editor needs FFmpeg with libx264. It assembles captured movement, held images, diagrams and captions into a silent H.264 video. Scene lengths are edited for readability. Use the JSON logs for timing.

```sh
.venv/bin/python -m tools.capture --only neon
.venv/bin/python -m tools.capture --only kit
.venv/bin/python -m tools.film --out .build/demo.mp4
```

To verify the checked-in files from the project root, run the following. The outer manifest covers the demo and the three evidence directories. The inner one is produced by the worker test itself. Fresh runs have new session names, timings and random boards.

```sh
(cd docs && sha256sum --check evidence/SHA256SUMS)
(cd docs/evidence/worker && sha256sum --check SHA256SUMS)
```
