# Play This Moment

Text version of the silent walkthrough recorded on the NVIDIA GB10.

## Neon Quay

**0:00 · Can chat break this gate?** A developer is testing a dash on stream. Can viewers try the same moment without downloading a build?

**0:05 · The first dash stops short.** Neon Quay runs inside an ARM64 Virtax VM. The browser shows its actual virtual monitor.

**0:09 · Change the tide.** Four pulses change the water texture on the GPU. The robot samples it to calculate each dash speed.

## Capturing and restoring the GPU

**0:14 · Press S to share.** Virtax captures the running machine at tick 58, resumes the source and creates three private copies.

**0:22 · 1,206 ms to capture.** The graphics journal alone is 93.4 MiB. Preparing and checking all three seats takes another 5.80 seconds.

**0:28 · Restore the GPU too.** Each VM resumes from the same capture. The renderer replays its VirGL command journal to rebuild the live textures.

**0:35 · Four matching screens.** Each copy must match the saved process, game tick, water checksum and every monitor pixel before it opens.

## Three players, one start

**0:40 · One link for chat.** Prewarmed seats were playable in 57 to 66 ms on loopback. The fourth viewer waits for a clean copy.

**0:46 · Pip tries 85%.** Each ticket controls one copy. Nova picks 55% power and Echo goes for 95%.

**0:50 · Three dashes at once.** The source stays still. Nova and Echo stop on the left. Pip lands on the other side.

**0:55 · Pip got through.** Two players hit the gate. Pip jumped from pixel 362 to 387 in one tick, skipping the entire collision zone.

## Taking over a returned game

**1:01 · Send the run back.** Pip adds a note. Virtax takes a second snapshot, this time of the player's running VM.

**1:06 · A playable report.** The creator can open the returned machine even after the player leaves.

**1:11 · Take control.** The return opened in 2.12 seconds. The developer can jump from the far side without changing Pip's copy.

## Reproducing the bug and testing the fix

**1:16 · Replay the exact input.** Restore tick 58 twice. Check the original run against Pip's frame, then load a replacement collision rule in the other VM.

**1:23 · 19 of 19 blocked.** The old rule missed 3 power settings. The new rule checks the entire path between ticks.

**1:28 · What chat sees.** Show the comparison on the same read-only OBS source. Notes, links and controls stay in the studio.

## Clearing the tide and exporting a test

**1:34 · Does the GPU state matter?** Restore the same start again. Keep the old code and 85% power. Clear just the water textures.

**1:39 · Now Pip is blocked.** The wind changed from -3 to -2. Recreating only the robot's position would have missed this bug.

**1:44 · Keep it as a test.** The downloaded file reproduces this deterministic game in a new VM, after the room closes.

## Startrail and the game kit

**1:50 · Another game. Same studio.** Startrail uses four small C hooks. Its board is generated at boot and lives in a GPU texture.

**1:56 · Each step burns a tile.** Nova plays four moves. A brand new game could have a different board, even with the same inputs.

**2:01 · Continue Nova's route.** The creator gets the actual board at move five and can play the next turn.

**2:06 · Two views of the same board.** The stream shows Nova at move five beside the developer at move six. The tile the developer left has disappeared.

**2:10 · Verify the route.** Replay the buttons from the shared VM. Compare the score, game fingerprint and final pixels.

## Reopening a saved return

**2:15 · After the stream.** Both snapshots were kept privately (2.73 GiB). A new studio restored them and verified the same route.

**2:22 · The source is yours.** Back in Neon Quay, the creator can still play independently. End the room to revoke its link and discard unsaved copies.

## A full room and cleanup

**2:27 · A full room.** Two groups returned six games. Freeing a place let a seventh player send theirs. A separate worker test checked cleanup.

**2:35 · Play This Moment** Give chat a playable moment. Get back a bug report you can keep playing.
