# Measured playtests

[Watch the walkthrough](../demo.mp4) · [Read the transcript](../transcript.md) · [Reproduce the installation](../setup.md) · [Follow the restore path](../architecture.md)

These are individual runs from 29–30 December 2026. The host was ARM64 Linux 6.17.0-1031-nvidia with an NVIDIA GB10 and driver 580.173.02. The GPU guest renderer reported `virgl (NVIDIA GB10/PCIe)`. The player, studio and stream view ran in separate browser contexts on the same host. Timings include local scheduling and recording overhead. Network distance, desktop composition, the OBS encoder and physical display latency are outside this measurement.

## Window game compatibility

The [framework results](windows/frameworks.json) cover 13 small programs and rendering configurations. Each used the same build in software preview and on the Virtax GB10 worker. All 91 monitor checks per backend matched an independently drawn 1280 × 720 reference. Each run also replayed from the shared position, continued after handback and left the source unchanged.

The checks cover Pygame, LÖVE, Godot 3, Godot 4.5.1 Linux and single-threaded Web exports, SDL2, GLFW, Canvas 2D, WebGL 2, Phaser with each renderer, Three.js and WebAssembly. The reported renderer identifies the monitor. A program inside the guest can use a software renderer. [Repeat the checks](../windows.md#reproduce-the-framework-checks) and certify your own build before sharing it.

The probes use the same window build inputs as `7ed080f`. The first twelve hardware configurations ran on worker `4790010a3`. The WebAssembly run reached the return on that worker, then ran out of GPU memory opening an unused CUDA context. We repeated the whole WebAssembly check on worker `2bc04c114` with deferred CUDA setup. The hardware figures are from the completed runs. A separate Godot Web preview under load missed inputs on replay, so the exact checks describe these runs only.

Three further Godot Web preview runs with software rendering and the WebKit DMA-BUF renderer disabled passed all seven checks each, including handback. We could not reproduce the earlier missed input consistently.

A separate [packaged LÖVE test](windows/love-archive.json) used a single `Board Game.love` ZIP containing the probe’s two Lua files. The same build matched all seven reference images in preview and on worker `2bc04c114`, continued after handback and left the source unchanged. Run the framework test with `--frameworks love-archive` to repeat it.

## Prepared game runtimes

The [prepared runtime run](windows/prepared.json) repeated all 13 configurations on worker `2bc04c114` with six empty guest archives. Every launch logged a prepared restore. All 91 reference frames on each backend matched, with identical game builds across the two backends. The six general web samples shared one WebKit archive. Godot 4 Linux, GLFW and SDL2 shared the native archive. Godot 4 Web used a separate 1 GiB guest.

Launches took 7.1 to 19.0 seconds from the start of guest setup through the first monitor read, including archive verification, import and game upload. These are individual timings on a shared test host. They exclude the initial [runtime preparation](../windows.md#prepare-a-runtime-for-repeated-launches), building the game and opening a browser. The report includes disk sizes and the resolved guest image for each profile.

## Dragging and aiming

The [drag checks](windows/drag.json) paired the same two builds in local preview and on the Virtax monitor. We decoded 44 full 1280 × 720 PNGs and checked their RGB pixels. Each saved hash covers the PPM header and uncompressed pixels. All 22 pairs matched, including the image after resuming a returned game and taking another move.

In the 480 × 360 probe, ten positions per backend also matched an independently drawn image with side bars. In [Bankshot](../windows.md#play-bankshot), the four keys, tap and drag each produced a different picture from the same start. The Bankshot check used the [updated display worker](https://github.com/wezn/virtax-arm64/pull/29). Both builds passed replay and left the source unchanged. The Bankshot comparison checks consistency across the two runs. Separate unit tests cover the puck physics.

## Window game motion

The [Beacon Bay recording](windows/beacon-bay.webp) shows two turns and two undos on Virtax. The animated WebP preserves all 53 sampled frames at 1280 × 720. Each decoded frame matched the guest monitor, and the last frame matched the opening. This clip measures the monitor output. The separate browser runs below check what the player sees.

The [image measurements](windows/motion.json) use identical input pixels for each pair of encoders. The sprite comparison uses `612d88a` as its reference. The scrolling comparison uses `64717ba`, which already has the sprite changes. Both compare with `cc1726e`. Sample counts and bytes exclude openings, metadata and network overhead. The normal path and PNG fallback both reconstructed the original pixels throughout. The sequence digest hashes the ordered binary SHA-256 digests of the PPM frames.

| Sample | Frames | Earlier image bytes | Updated image bytes | Saved |
| --- | ---: | ---: | ---: | ---: |
| Startrail | 24 | 98,868 | 80,040 | 19.0% |
| Bankshot | 126 | 1,265,049 | 1,127,309 | 10.9% |
| Beacon Bay | 170 | 5,297,727 | 4,340,289 | 18.1% |
| Star Chart scroll probe | 78 | 50,475,063 | 1,373,551 | 97.3% |

The first three samples used 16.7% fewer image bytes in total. The [scrolling probe](../../tools/window_fixtures/scroll/map.js) is a favourable case for reusing a picture. A fixed telescope sits over a star chart that moves in whole pixels. Camera rotation, scene cuts and full-screen effects may still require a large update.

On the Virtax worker, Chromium, Firefox and WebKit each ran a desktop and a phone-sized playtest. All 159 moving pictures sampled for a full browser readback matched the guest. All six runs recovered from a failed WebP decode, continued scrolling over PNG and caught up after the studio deliberately skipped updates. Follow the [motion check instructions](../operations.md) to repeat the browser tests.

## Reconnecting during a camera move

The [camera measurements](windows/camera.json) compare two ways to send the same recorded 1280 × 720 pictures. In `f89a487` the camera scrolls from a fixed reference throughout a move. In `a2f6518` it can use up to eight newer references. For the 78 Star Chart frames above, image bytes fell a further 42.6%, from 1,373,551 to 788,181. For three longer pans, 226 frames went from 9,203,397 to 2,384,469 bytes, a 74.1% reduction. Both paths reconstructed the original pixels. A second simulated viewer received only every third update and the final frame over PNG. All 111 of those checks matched.

In a separate Chromium trial over loopback HTTPS with 40 ms of added delay each way and 10 Mbps per direction per connection, the browser went offline after the first new picture of each move. The table counts full images on the replacement socket and measures time from input to playable controls. The guest took about two seconds per move. Each row is a single live run, so sampling and scheduling differ.

| Viewer behavior | Full images per reconnect | Right | Down | Left |
| --- | ---: | ---: | ---: | ---: |
| Repeated full images | 10 | 6.41 s | 5.90 s | 6.90 s |
| Reuse the first received image | 1 | 2.12 s | 3.88 s | 2.19 s |
| Also advance the camera reference | 1 | 2.17 s | 2.14 s | 2.14 s |

All 119 sampled moving frames in the updated desktop and phone-sized tests across Chromium, Firefox and WebKit matched the guest. All six tests exercised a delayed studio and PNG fallback. These measurements cover the viewer connection. A successful display alone does not establish that the guest can still be captured after a long animation.

## Returning a full turn of camera moves

The previous window adapter accumulated 347,222,264 bytes in the VirGL journal on the first long pan and the worker refused capture by the second. After [renewing the presentation resources](../architecture.md#keeping-scrolling-windows-playable), the [16-move Virtax test](windows/journal.json) sampled 1,318 changed images. The journal at each stop stayed between 3,705,152 and 3,737,776 bytes. This measures retained history at a move boundary, not peak memory during the animation.

The route repeats three circuits to check the same four landings, then ends at a fifth position. The test captures that return, removes the player VM and restores the return. One more input takes the creator to a known earlier position. The original remains at the opening. Run `.venv/bin/python -m tools.window_journal` on a [prepared web worker](../windows.md#bring-a-browser-game) to repeat the check.

## Startrail motion on Virtax

The [motion measurements](discovery/motion.json) pair six inputs on the same Startrail board. The original build sent three 640 × 360 JPEGs per move. The updated build produced eight or nine lossless updates per move at 1280 × 720. The combined image payload fell from 1,542,827 to 323,971 bytes, a 79% reduction. This excludes the opening image, state messages and network overhead. Each landing matched the original monitor hash, tick, field, score and outcome.

On the host, the first changed picture was ready after 34.8 ms on average in the original build and 26.5 ms in the updated build. Average command completion rose from 152.5 to 159 ms. These timings cover the game and monitor capture. The browser renders afterwards.

In two separate browser trials, Chromium, Firefox and WebKit displayed 5–9 distinct canvas images per move over 36 inputs. On separate moves, all 177 sampled animation images matched the corresponding guest pixels. A delayed studio caught up after missing several moves. Run `.venv/bin/python -m tools.motion_test --hardware --engines chromium firefox webkit` to repeat the [browser checks](../../tools/motion_test.py) with a desktop and emulated phone layout.

A separate Chromium test used the local HTTPS proxy with 40 ms added in each direction and a 10 Mbps limit per direction per connection. The first canvas change took 130–143 ms. Both players recovered their exact screens 1,065 ms after their connections were cut. A longer GPU test verified captures and restores at turns 12, 28 and 40. The last capture used 1,732,620 bytes of the 512 MiB graphics journal.

## Startrail in 0.6.1

The [22-second local playtest](../quick-start.mp4) follows three automated Chromium players from one [opening board](discovery/board.png). They can tap a tile in the [phone layout](discovery/phone.png), choose different routes and change their minds. The [stream view](discovery/stream.png) shows the original alongside the three copies. The creator continues an unfinished return. The clip ends on a different, untouched board and includes English captions.

This recording uses `./ptm play` and Mesa software rendering on 30 December. The [frame checks](discovery/recording.json) compare each player's game with the source, the return and the creator's copy. The creator received the exact returned frame and moved independently. The private note stayed off the stream. All 152 game images checked during stream layout updates were ready for display. The recording cuts directly from the takeover to the fresh board.

The [browser checks](discovery/browsers.json) cover 19 practice screens and 51 general screens in each of Chromium, Firefox and WebKit. They include touch input, keyboard controls, fullscreen, undo after a reload, retry, one-tab handoff and axe-core checks. The phone sizes are emulated. To repeat the puzzle checks, run `.venv/bin/python -m tools.practice_test --engines chromium firefox webkit --axe /path/to/axe.min.js`. [Try the puzzle](../../README.md#which-way-would-you-go) without seeing a solution.

The [delivery test](../../tools/delivery_test.py) delays decoding one monitor during the switch to a grid and again during a takeover. The stream keeps the current scene visible until the next scene is ready. If the creator cancels a takeover before it loads, it stays off the stream. Run `.venv/bin/python -m tools.delivery_test --browser chromium` or substitute `firefox` or `webkit`.

## One-tab practice in 0.6.0

The archived [31-second gate reproduction](practice/quick-start.mp4) reveals the Neon Quay solution. It follows the local software preview in one browser tab and includes English captions. [Run the regression](../../README.md#reproduce-the-recorded-bug) or compare the GPU screenshots below.

[Open the studio](practice/start.png) · [Adjust power](practice/player.png) · [Send a turn](practice/sent.png) · [Take over](practice/handback.png) · [Continue the run](practice/takeover.png) · [Check the fix](practice/patch.png)

In the [GPU rehearsal](practice/gpu.json), a player tried an 85% dash, returned the run at tick 39 and continued to tick 56 in the studio. The first takeover frame matched the returned frame. The patch then stopped all 19 dash settings. The rehearsal also revoked a pass before admission, recovered in the same tab and repeated the handback from an [expanded Startrail game](practice/expanded.png).

The [browser checks](practice/browsers.json) cover 51 general screens and 12 practice screens in each of Chromium, Firefox and WebKit. They include keyboard and touch input, native fullscreen, in-page expansion, blocked clipboard and storage access, and checks with axe-core. The phone layouts use emulated viewports. The [HTTPS test](practice/https.json) exercised a real viewer proxy, a dropped connection and a simulated system share picker. It sent no invitation to an external app.

To reproduce the practice flow, use `.venv/bin/python -m tools.practice_test --engines chromium firefox webkit` with the browser engines installed. Add `--axe /path/to/axe.min.js` for the automated accessibility checks. Use `--hardware` on a prepared GPU worker.

## Installing and upgrading 0.6.0

The [release checks and archive digests](practice/acceptance.json) cover application commit `ae06a63b77a0`. Independent clean builds produced identical archives. The standard package ran the software preview. The offline package ran on the GPU using Python 3.12 with 13 embedded wheels and an empty package cache. A forced service restart recovered a protected room, the previously submitted run and the waiting link.

The [upgrade drill](../deploy.md#upgrade-and-rollback) used the 0.5.0 offline release, upgraded to 0.6.0, rolled back and activated 0.6.0 again. The studio recovered a protected room in each direction. The exported tests and JUnit results were byte-for-byte identical. These rehearsals used disposable installations on the development host.

## Stream rehearsal

The [hour-long run](stream/hour.json) used revision `eeb2029` on the GB10. A single read-only stream connection followed Neon Quay through 64 rooms in 65 minutes and 56 seconds. In each room three players and three queued viewers waited 35 seconds before play. These were scripted HTTP and WebSocket clients on the host. The test checked all 64 broadcast takeovers and 192 queue promotions, and matched 352 returned runs to 32 full batches of six and 32 closing batches of five. The six distinct cases retained both image hashes. The worker had no remaining resources from this run at shutdown.

Preparing three seats after capture took a median 5.72 seconds and a 95th percentile of 7.83 seconds. Refilling them from the start of three concurrent submissions took 9.97 and 12.71 seconds respectively. The 95th percentiles use nearest rank over 64 rounds. After each room the studio process alone held 23–29 open files. Its resident memory rose from 86.3 MiB after the first room to 101.3 MiB after the last, peaking at 101.6 MiB. These samples exclude worker and guest memory.

The [12-round lobby rehearsal](stream/candidate.json) used revision `5f97964` with the new **Share to lobby** action. Six rooms opened unlisted and the creator listed each later. Six more appeared in the lobby as soon as all three seats passed verification. The script alternated these paths with one continuous read-only display. All 72 viewer sessions, 36 queue promotions, 66 submitted runs and 12 broadcast takeovers matched. The median time after capture to prepare three seats was 5.60 seconds. Refilling them after three simultaneous submissions took a median 10.21 seconds. The run took 5 minutes and 39 seconds and released all of its resources.

For the [32-round GPU run](stream/rounds.json), one studio shared an unchanged Neon Quay game for 13 minutes and 34 seconds. Each round used three active players and three queued clients over loopback HTTP and WebSockets. The 192 sessions were spread across 32 rounds. These were scripted clients, with real GPU guests, moves and captures.

- The first three players sent their games back. All 96 queued players accepted a timed offer and started on the original frame. The studio restored a return while more players submitted their runs.
- Sixteen batches filled automatically at six reports. Sixteen saved five reports at close. All 176 notes matched the expected submissions. Combining the 32 batches produced six distinct cases, one per dash setting, including the hashes of both full-resolution images.
- The median time to prepare three seats after capture was 5.52 seconds. The median from starting three concurrent submissions to refilling the seats was 9.73 seconds. Post-round samples showed 25–26 open files and 80–91 MiB of resident memory for the studio process alone. Each closed round left only the source game and its reset point. The worker reported zero remaining resources for this rehearsal after shutdown.

An earlier rehearsal exposed a timing issue. The guest could reply while the host still displayed the penultimate animation frame. The [current presenter and driver](../architecture.md#vm-and-gpu-path) compare the final RGB page before accepting a move. [Display tests](../../tests/test_display.py) inject late and stuck frames. The completed run above uses that check.

### Regression tests from viewer reports

In the [GPU browser exercise](stream/batches.json), the creator [combined three saved batches](stream/combined.png) containing eight reports into two Neon Quay tests. Both original dashes reproduced the return images. The replacement gate blocked all 19 power settings in each [JUnit result](stream/combined.xml). Selecting **Player reports** on the two cases accounted for all eight notes. Neither JUnit nor the ZIP contained those notes.

The studio also ran two saved Startrail routes while OBS kept showing Neon Quay. The [compatible build](stream/compatible.xml) changed only the manifest and passed both strict image checks. A [deliberately broken build](stream/expected-failure.xml) awarded two points for one star. The test that collected it failed on score while the other passed. Both images still matched. The developer staged the builds on the host without interrupting OBS.

In [Test history](stream/comparison.png), the creator saved a second, non-strict reference run before checking the scoring change. [The comparison](stream/comparison.json) found one new failure. Selecting the older build and reversing the comparison showed one fix. The strict run stayed out of the reference choices. After removing the original playtest and restarting the studio, the browser and CLI downloads of the strict run still matched the original JUnit file byte for byte.

### Full rooms and timed turns

In the [eight-seat exercise](stream/load.json), capture took 1.16 seconds and preparing eight seats took another 14.77 seconds. A burst of 600 lobby polls and 120 preview requests in 53 ms triggered 100 and 20 retry responses respectively. Those requests reserved no places. All 72 subsequent lobby entries received the starting JPEG within 24 ms on loopback. That measures scripted clients receiving bytes, excluding browser rendering.

Eight clients moved and 64 waited. The next join received HTTP 429. Six concurrent submissions filled the inbox. After collection the other two players retried successfully. Eight waiting players took fresh seats in order and closing the room revoked all 72 tickets. In [four Chromium contexts](stream/turns.json), a connected viewer missed a ten-second offer, another passed, and the third accepted the same untouched game. A reload kept the original deadline.

Two failure drills used disposable state. A [locked results directory at expiry](stream/expiry.json) stopped the final save. The room released the seats, held the report and saved it after the lock cleared. A [staged game](stream/recovery.json) survived two forced exits and a suspension with the build’s original folder removed. The studio recovered two submissions, remembered automatic collection, kept a saved batch and recovered a subsequent submission. No resources belonging to the drill remained on the worker.

### Viewer site, lobby and QR codes

The [viewer check through Caddy](stream/proxy.json) used revision `32b98e5`, HTTPS and WSS on loopback with 40 ms of delay each way and a 10 Mbps limit per direction per connection. It matched 16 assets, found one connected display and confirmed that the viewer origin hid the private routes. The anonymous device check passed on Chromium, Firefox and WebKit. Each browser preserved a test ticket and draft without reserving a seat.

A Chromium player joined in 842 ms. A new frame appeared 244 ms after a click. The viewer reconnected to the same pixels in 917 ms, kept a private draft and sent a single report.

The same test read three kinds of QR code from the stream page. It checked the waiting lobby, the lobby with a listed round and the direct play link. Each decoded at 1920, 1280 and 854 pixels wide. The test also encoded each full-size image with FFmpeg using H.264 at CRF 28 and 4:2:0 chroma subsampling, scaled to 1080p, 720p and 480p. All nine decoded frames matched their intended links. Opening the lobby reserved no seat. Test an actual phone and the final broadcast path separately.

The [two-round lobby test](stream/lobby.json) used a narrow browser and a desktop browser. It checked manual entry, retry delays, a missing preview, returning between rounds and closing the lobby without ending a player's turn. Across [three launches](stream/lobby-restart.json), a browser tab stayed on its kept waiting link through a restart. The private links changed and the next room stayed hidden until the operator listed it. The viewer joined and played. A full reset revoked the link permanently and the operator also removed a replacement while the studio was stopped.

### Large suites and feedback search

The separate [64-board software exercise](stream/selection.json) used native Startrail processes with 64 distinct starting variants. The tester stopped one run, started another, reloaded the creator browser and opened the completed report. All 64 start and return image pairs matched, the ZIP and JUnit names agreed, and the first and last cases opened their original private notes. After saving the report and reloading, the JUnit bytes were identical and rerunning all 64 cases showed no changes.

The [feedback search test](stream/feedback.json) populated all 256 batches with 1,536 simulated reports for 64 boards recorded in software. Opening the [private search view](stream/feedback.png) took 182 ms on this host. The studio warned that storage was full and reported one free slot after one batch was removed. Searching names and notes sent no requests. A 240-character note containing markup displayed as text. The individual JSON download matched the original case byte for byte and passed a strict replay in a new process.

### Saved starts and recovery after expiry

The [named starts rehearsal](stream/starts.json) kept three GPU snapshots of two distinct positions. The first came before opening the room. The creator moved on, then saved both the shared starting position and the current game. A private backup occupied 4,285,127,261 bytes. With the original library unavailable, a new studio restored both positions, including the process identifiers and original pixels. The creator used the [private preview](stream/saved-start.png) and undo, then deleted a saved file while its restored copy was running. A new player still received the correct board. The [exercise](../../tools/starts_test.py) runs on the prepared worker with `.venv/bin/python -m tools.starts_test`. Allow enough free space for three copies of the saved games plus room resources.

The [expired room restart drill](stream/final-save.json) kept results storage locked, waited for the timer to expire, then killed only the disposable studio. Recovery brought up the private studio in 2.23 seconds without allocating viewer seats. Old links could not enter. A normal stop was refused, so the operator suspended the protected room. Both restart drills extracted feedback while the studio was stopped with no connection to the worker. Repeating the extraction left the same file and recovery record intact. When storage was available, the expired room finished with one verified batch containing the original note, frame hash and replay verdict. The drill left no worker resources.

### Browser compatibility

The [browser checks](stream/browsers.json) cover 49 views in each of Chromium, Firefox and WebKit with axe enabled. These include keeping a waiting link, sharing directly to the lobby and checking the stream connection. The [device check](stream/connection-check.png) covered a successful handshake, an unavailable studio, an unexpected proxy page and a failed WebSocket. There were no browser exceptions or automated accessibility violations in the tested views. This run used software rendering on Linux. Manual assistive technology checks and real phones on an external network remain separate checks.

## Signal Cove from a new project

[GPU run](stream/starter.json) · [Phone layout](stream/signal-cove.png) · [Replay file](stream/signal-cove.json) · [Start your own game](../../sdk/README.md#start-a-project)

On revision `32b98e5`, the test generated a default Signal Cove project in a new directory, built and staged it, then removed the developer's build directory. The studio switched to its own copy. A viewer in a 390-pixel-wide Chromium window pressed **Left**, then **Center**, and returned the running puzzle with a private note. The creator opened that return and pressed **Right** to win.

After shutdown the test rebuilt the game from its sources and ran the downloaded replay on the GPU in a fresh guest. The opening and returned images both matched the original pixels. The replay reproduced the score and beacon state. The private batch kept the note and the downloaded test excluded it. The studio, viewer and completed puzzle also passed the automated accessibility checks at their recorded window sizes, with layout checks from 320 to 1,280 CSS pixels.

## Neon Quay at tick 58

[Browser and CLI data](neon/walkthrough.json) · [Exported test](neon/download.json) · [Studio](neon/studio.png) · [Phone viewport](neon/phone.png) · [Stream](neon/diverged.png) · [On-air fix](neon/on-stream.png) · [Patch](neon/patch.png) · [Control](neon/tide.png)

The [browser test](../../tools/walkthrough.py) opened a private studio and a separate read-only view. The creator tried the gate, reset, stirred the water four times and pressed S. The room checked all three copies against the source before the invitation became available.

| Operation | Recorded duration | Measurement |
| --- | --- | --- |
| Capture the shared point | 1,206 ms | Renderer preflight, worker capture and resulting record check. The VirGL sidecar occupied 97,906,688 bytes. |
| Prepare three seats | 5,796 ms additional | Three sequential restores, including guest and monitor verification. Individual restores took 1,563, 2,050 and 2,150 ms. |
| Join an available seat | 66, 62, 57 ms | Browser navigation to enabled power control, decoded first image and two animation frames over loopback. |
| Act on a seat | 78, 77, 78 ms | Dash click to an animation frame with a new, fully loaded 640-pixel-wide browser image. |
| Capture the viewer’s return | 1,434 ms | Same capture procedure, now on an already restored guest at tick 81. |
| Open the return for the creator | 2,117 ms | Restore to a separate machine and verify the returned state and original 1280 × 720 monitor. |

The creator waited about **7.00 seconds** for capture and preparation combined. A cold game boot is separate. The browser join figures apply only to the first three prepared seats. A fourth browser waited for a clean replacement. This single local trial gives no guarantee about internet latency or throughput.

The test sent three dashes without waiting for the previous dash to finish. At 55% and 95% the gate held. At 85% the game crossed a closed gate. The creator's screen remained unchanged. A reload recovered the same seat. A retry restored the shared scene. The fourth player received the original frame after a player left. Closing the room revoked the players’ access.

The reviewer restored the return, verified its image and jumped. Replaying the same 85% move from the first snapshot matched the returned frame byte for byte before JPEG encoding. On separate copies the patched rule stopped that dash and clearing the GPU water changed the original dash outcome. The original rule blocked 16 of 19 powers. The patch blocked all 19. The range check calls the native collision loop for each power. The reported power is the one played through the full graphics path on each branch.

The read-only browser stayed on the grid until the creator chose to present a run. It followed the takeover, both comparisons and a switch back to the grid. The tests checked that player notes stayed private. The browser tests use Chromium at 1440 × 810 and 1920 × 1080 for the stream view. They do not measure an OBS encoder.

The browser downloaded the case, shut down the studio and ran the file through `./ptm check` on a new VM. The build and both original monitor digests matched. To try it with software rendering, run `./ptm check docs/evidence/neon/download.json --preview`. A different renderer can produce different pixels. The exported test tracks the simulation outcome independently.

## Startrail and saved review

[Browser data](kit/walkthrough.json) · [Input trace](kit/inputs.json) · [Source](kit/studio.png) · [On-air takeover](kit/on-stream.png) · [Replay](kit/replayed.png) · [Reopened game](kit/reopened.png)

The [second test](../../tools/kit_walkthrough.py) made one move on a randomly generated board before sharing. A viewer played Up, Right, Down, Right and returned their running game. A second viewer followed a different route. The replay and the original return had the same monitor hash at move five.

The operator saved the pair of snapshots (2,934,733,846 bytes together, about 2.73 GiB), stopped the studio and opened the pair in another process. The test continued from the returned position, compared its next state, and verified the route again. The test then deleted its own archive. The repository contains observations and inputs only. It contains no saved machines, worker credentials or invitation URLs.

## Independent worker check

[Raw results](worker/proof.json) · [Case](worker/gate.json) · [Original](worker/original.jpg) · [Patched](worker/patched.jpg) · [Cleared tide](worker/without-tide.jpg)

[The worker test](../../tools/prove.py) ran separately from the movie. It started at tick 18 with zero pulses. Its cold source preparation took 9,974 ms. All three initial monitor hashes and GPU fingerprints matched. The same 85% defect occurred. This earlier tide blocked 15 of 19 powers under the original rule. The patch blocked all 19. After teardown the worker catalog reported zero machines, networks, disks and restore points belonging to this run.

The [recovery test](../../tools/recovery_test.py) deliberately interrupts a single request in its own adapter after a player has sent a run and left. The queue stays put while another player dashes. The creator can click **Restore seat** to replace the unavailable copy and admit the waiting viewer at the correct frame. The test checks that the earlier return survives and that the studio and player controls fit at nine viewport widths from 320 to 1,440 pixels.

## A viewer reconnecting over HTTPS

The [Caddy exercise](../../tools/proxy_test.py) used a temporary certificate and an independent 390 × 844 Chromium context. The [local relay](../../tools/viewer_link.py) between Caddy and the viewer service added 40 ms each way and limited every TCP connection to 10 Mbit/s per direction. The relay disconnected all of its test connections while the player was drafting a report after an 85% dash at the opening tide.

In [this run](reconnect.json), the viewer could play after **802 ms**. The first new image arrived **242 ms** after the click. The browser reconnected over WSS and loaded the same pixels in **698 ms** without reloading the page. The note survived. The creator got one report from one player and its raw frame hash matched the independent worker test. The viewer listener returned 404 for the private studio, OBS and case routes.

This measures an artificial delay and rate limit on loopback. DNS, public TLS, Wi-Fi, packet loss and real internet routing were outside the test. No public endpoint or system trust change was needed.

## A full room

The [capacity test](../../tools/capacity.py) opened fifteen local viewer sockets. Three players controlled separate VMs and twelve clients waited in order. A sixteenth join received HTTP 429. All fifteen began with the same JPEG. The [recorded result](capacity.json) comes from the GPU backend.

Two batches of three players dashed, sent their games back concurrently and left. For each batch, the creator received three unique notes attached to the correct monitor hashes. The first three people in line were promoted with fresh starts. At six live returns, sending a seventh received HTTP 409. Removing one return opened a place for the waiting player without restarting the room. All fifteen viewers received revocation on leave or closure. The old link then returned HTTP 410.

The capacity test exercises the HTTP and WebSocket protocols directly. The independent browser test checks the same inbox behavior with a reduced one-place limit, including confirmation, cancellation and draft preservation.

## Reproduce

From a [prepared GPU checkout](../setup.md#2-prepare-the-real-worker), run the following. Give the archive test several GiB of extra temporary storage.

```sh
.venv/bin/python -m playwright install chromium --only-shell
./ptm prove --out .build/proof
.venv/bin/python -m tools.walkthrough
.venv/bin/python -m tools.kit_walkthrough --archive
.venv/bin/python -m tools.starter_test --hardware
.venv/bin/python -m tools.recovery_test --hardware
.venv/bin/python -m tools.capacity --hardware
.venv/bin/python -m tools.proxy_test --hardware   # requires Caddy and OpenSSL
.venv/bin/python -m tools.proxy_test --hardware --constrained --encoded-qr --all-browsers --out .build/reconnect.json
.venv/bin/python -m tools.soak --hardware --stream --rounds 32
.venv/bin/python -m tools.soak --hardware --stream --rounds 12 --out .build/lobby-rounds
.venv/bin/python -m tools.soak --hardware --stream --rounds 64 --think-seconds 35 --out .build/hour-stream
.venv/bin/python -m tools.load_test --hardware
.venv/bin/python -m tools.lobby_test --hardware
.venv/bin/python -m tools.turns_test --hardware
.venv/bin/python -m tools.collection_test --hardware
.venv/bin/python -m tools.collection_test --hardware --expiry
.venv/bin/python -m tools.results_test --hardware --kit
.venv/bin/python -m tools.restart_test
.venv/bin/python -m tools.restart_test --expiry
.venv/bin/python -m tools.backup_test --hardware
.venv/bin/python -m tools.suite_test
.venv/bin/python -m tools.feedback_test
```

See [browser checks](../operations.md#checking-the-browser-experience) to install Firefox and WebKit for `--all-browsers` and the optional axe checks. Omit `--all-browsers` for Chromium alone.

To record fresh footage, start with the two data sources for the capacity and cleanup panel. The two capture commands then run the browser tests including the archive round trip. The editor needs FFmpeg with libx264. It assembles captured movement, held images, diagrams and captions into a silent H.264 video. The same frame counts produce nine MP4 chapters and a timestamped transcript in the recording directory. Scene lengths are edited for readability. Use the JSON logs for timing.

```sh
./ptm prove --out .build/recording/worker
.venv/bin/python -m tools.capacity --hardware --out .build/recording
.venv/bin/python -m tools.capture --only neon
.venv/bin/python -m tools.capture --only kit
.venv/bin/python -m tools.film --out .build/demo.mp4
```

The [offline checks](../../tests/test_evidence.py) compare the two exported cases, game observations, full-room and reconnection results, and the Startrail input trace with their corresponding hardware runs. To verify the files alone, use the following commands from the project root. The outer manifest covers the demo, transcript, capacity and reconnect results and the three evidence directories. The worker generates the inner manifest. Fresh runs have new session names, timings and random boards.

```sh
(cd docs && sha256sum --check evidence/SHA256SUMS)
(cd docs/evidence/worker && sha256sum --check SHA256SUMS)
```

## Repeated GPU playtests

The [12-round log](soak.json) records 72 viewer sessions and 36 returns over 269 seconds on the GB10. Each round checked six live connections, concurrent duplicate moves, three submitted games, three clean queue promotions, one takeover and all six revocations. The source remained unchanged. The studio checked worker inventory after each round and again after shutdown. It left zero machines, disks, networks and restore points from that test.

The studio had 23 file descriptors at every post-round sample and its resident memory ranged from 77 to 88 MiB. This measures the Python service alone. The median interval from starting three simultaneous submissions to all three waiting players receiving clean seats was 9.98 seconds on loopback. It includes capture and preparing replacement VMs. [Repeat the protocol](../operations.md#checking-repeat-play) on your own worker to size the room.

## Restoring a saved Startrail game

The [GB10 recovery drill](backup.json) copied and verified 2,880,361,337 bytes in 4.25 seconds on local storage. The saved game accounted for 2,880,359,183 bytes. A results-only backup of the batch and test report contained 2,154 bytes of data. The operator verified its checksum, restored just the test report, compared the exported JUnit bytes and then added the selected feedback batch.

With the original directory unavailable, the operator checked the full backup, ran a dry run and restored it into empty storage. The restore command took 5.75 seconds. A second restore skipped every file. The original shared screen, the submitted game and its next move all matched after importing the pair. An exported regression from the restored results passed in a fresh guest. [Repeat the drill](../backup.md#rehearse-on-a-disposable-studio) on the same worker type.

## Starting a second round from a takeover

The [three-round GB10 rehearsal](rounds/rounds.json) started a room on a random board. A player moved, the creator took over and moved again, then made that position the source. The current room kept the old start. The next two guests both matched the takeover screen. Undo restored the initial source without changing the second room. Its [downloaded replay](rounds/relay.json) includes the first three moves as setup and reproduced the next move after a fresh boot.

After a shutdown the studio opened each archived position as the source and prepared a third room from the player's return. Both guests matched the original return. Repeat with `.venv/bin/python -m tools.relay_test --hardware` on a compatible worker.
