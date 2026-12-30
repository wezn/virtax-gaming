# Play This Moment

A game developer is livestreaming an unreleased build. Someone in chat says the dash can slip through a locked gate. The developer can offer the exact scene to a few people, pick up the game of the person who got through, and run a test before the next build.

## The complete playtest

| Person | What they do | How to tell it worked |
| --- | --- | --- |
| Creator | Start a trusted native game in a dedicated ARM64 guest. Move to an interesting turn, edit the challenge and share it. | All three seats match the source’s process, simulation, GPU fingerprint and first monitor image. The creator can keep playing. |
| Stream operator | Add the read-only view to OBS. Paste one player URL in chat. Show a return or fix on the same source when ready. | The stream switches between the four monitors and a side-by-side comparison. Controls, login links and private notes stay in the studio. |
| Player | Join from a desktop or phone browser, make a move, retry or reload. | The server sends actual monitor frames. Retry restores the shared point. A reload can reclaim the same seat. Other players continue independently. |
| Fourth player | Wait for a seat. | A departing player’s used copy is replaced. The next person starts at the creator’s original turn. |
| Bug finder | Send the running game back with an optional note. | The studio receives that player’s capture and inputs. The creator can continue the actual returned state after the player leaves. |
| Developer | Rerun the inputs from the first capture. In Neon Quay, try the second collision routine and download a regression case. | Replaying the original returns the same pixels. The replacement stops the offending dash and passes the 19-power check. |
| Reviewer | Keep a run locally, shut down and open it again. | Both points are verified on import. The reviewer can play the returned game or repeat the route from its start. |
| Operator | End the room, stop the studio and remove any saved pairs no longer needed. | Old invitations and seat tickets stop working. The worker releases the session’s temporary resources. Explicitly saved pairs survive. |

See the [measured results](evidence/README.md), [runbook](setup.md) and [architecture](architecture.md).

## Which games fit

**Signal Cove** is the standalone starter for game developers. It implements the four game hooks in one source file. Its three controls operate the lighthouses in a five-move puzzle. The generator also provides the runtime, a build recipe and a recorded test. [Start a project](../sdk/README.md#start-a-project) to develop it outside the studio checkout.

**Neon Quay** shows how to connect a specific bug to a portable test. The water simulation is on the GPU. A different tide can change the dash outcome. This game includes a deterministic setup sequence, an assertion about gate crossing and a compatible native patch. It produces a small regression file.

**Startrail** shows what the reusable [game kit](../sdk/README.md) does without a special-purpose regression runner. A new GPU game gets a random board. The creator can replay a four-button route from the original board or take over the returned game. It has no save or load function. A move list alone omits the board, so persistent review keeps the two Virtax archives.

Start with puzzles, tactics, a tricky platforming move, or a graphics experiment with short bursts of input. The creator chooses a turn to share. The game exposes a small set of buttons, draws a stable frame between moves and reports an observation the studio can check. There is no need to predict a rare event automatically.

## Choosing the implementation

- For a game that already has a complete, cheap save file and browser build, distributing a save and that build may be simpler.
- A video or a single shared controller lets people watch or take turns. This workflow needs several independent attempts at once and a playable return from any one of them.
- A recorded input sequence is excellent for a deterministic build. It loses the exact return if a fresh process picks a different board or a replay diverges. Keeping two VM captures permits both inspection and independent replay.
- A VM checkpoint is the mechanism behind the fork. The extra work here is preparing several verified running copies, keeping their controls separate, handing back a changed copy and checking it against the first capture. The GPU extension matters when restoring the CPU alone leaves the graphics context or simulation behind.

## Operating envelope

One operator and one active room per studio. The defaults are three warm players and twelve queued viewers, configurable up to eight and 64 respectively. A room holds up to six live reports at a time. The creator can remove a return or enable [automatic batches](replay.md#automatic-batches) to save reports and free their playable copies. The default lifetime is 45 minutes. The operator supplies the host and optional HTTPS endpoint. The launch, rehearsal and cleanup commands all run locally.

Only trusted Linux games belong on this development worker. The project includes no arbitrary upload service, desktop capture, chat account integration, public hosting, or broadcast audio. The browser takes discrete actions and displays lossless updates from the 1280 × 720 virtual monitor. Slow connections can skip intermediate pictures. Games that need continuous analogue control, low-latency audio or an unbounded graphics command history need a different integration. A restored machine retains its old executable. A new binary needs a compatible fixture or a game-specific migration.
