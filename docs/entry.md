# Virtax holiday hackathon entry

**Play This Moment** · [README](../README.md) · [2m 41s demo](demo.mp4) · [Transcript](transcript.md) · [Hardware runs](evidence/README.md) · [Technical design](architecture.md)

## What we built

A game developer presses S on stream and chat can play independent copies of that exact moment in a browser. Play This Moment uses our ARM64 Virtax worker with virtio-gpu and VirGL to capture the live game, verify three running copies against the original monitor and let a player send their own state back. The developer can play from the returned VM, then replay the same inputs from the first snapshot to check a fix. On an NVIDIA GB10 we demonstrated a collision bug that disappears when the GPU water state is cleared, and a second game whose randomly generated board survives a complete studio restart.

## Where to look

The [judging criteria](https://virtax.dev/hackathon/) emphasize the technical use of Virtax, difficulty and execution.

- **Using Virtax.** [Lifecycle adapter](../serve/virtax.py), [verified restore](../serve/game.py) and [the GPU worker](https://github.com/wezn/virtax-arm64/tree/2bc04c1145fc9ce7146a85f3152a1876c90c3cce/worker/gpu/virgl).
- **Hard part.** Run three independent continuations with live GPU objects, then capture an already restored game and prove that the developer can continue it. The [control experiment](evidence/neon/walkthrough.json) keeps the tick and power fixed and clears only the tide.
- **Engineering quality.** [Seat lifecycle](../serve/room.py), [capability separation](../serve/http.py), [restartable archive pairs](../serve/library.py), [browser checks](../tools/walkthrough.py), [full-room proof](evidence/capacity.json), [game kit](../sdk/README.md) and [worker cleanup proof](evidence/worker/proof.json).
- **Provenance.** The [README](../README.md#what-we-built-during-the-virtax-holiday-hackathon) distinguishes the new app and worker extension from upstream dependencies.

## Before hand-in

The release is private. No submission or hosted playtest is part of the build. Under the [event rules](https://virtax.dev/hackathon/), the closing time is **2 January 2027 at 23:59 CET**, which is **22:59 in the UK**.

1. Confirm eligibility and registration on the event page. Members must be 18 or older, on a single team of one to four, and join the hackathon channel in the organizer’s Discord. The registration page asks for a GitHub star and acceptance of the rules.
2. Decide how to license and publish the application. The [submission form](https://virtax.dev/hackathon/submit/) requires a public repository. Verify the README, worker link and files while signed out. Never include local credentials or VM archives.
3. Provide a video link accessible to the judges. The included [MP4](demo.mp4) is under the three-minute cap. Check playback while signed out. If published in a public GitHub repository, an accessible raw file link is one option.
4. Use the registered team name and a member’s email on the form, the two accessible links and the paragraph above. A hosted demo is optional. Keep the studio and OBS URLs private. The last submission before closing counts.
