# Virtax holiday hackathon entry

**Virtax Gaming** (originally *Play This Moment*) · [README](../README.md) · [2m 41s demo](demo.mp4) · [Transcript](transcript.md) · [Hardware runs](evidence/README.md) · [Technical design](architecture.md)

## What we built

A game developer presses S on stream and chat can play independent copies of that exact moment in a browser. Virtax Gaming uses our ARM64 Virtax worker with virtio-gpu and VirGL to capture the live game, verify three running copies against the original monitor and let a player send their own state back. The developer can play from the returned VM, then replay the same inputs from the first snapshot to check a fix. On an NVIDIA GB10 we demonstrated a collision bug that disappears when the GPU water state is cleared, and a second game whose randomly generated board survives a complete studio restart.

## Where to look

The [judging criteria](https://virtax.dev/hackathon/) emphasize the technical use of Virtax, difficulty and execution.

- **Using Virtax.** [Lifecycle adapter](../serve/virtax.py), [verified restore](../serve/game.py) and [the GPU worker](https://github.com/wezn/virtax-arm64/tree/2bc04c1145fc9ce7146a85f3152a1876c90c3cce/worker/gpu/virgl).
- **Hard part.** Run three independent continuations with live GPU objects, then capture an already restored game and prove that the developer can continue it. The [control experiment](evidence/neon/walkthrough.json) keeps the tick and power fixed and clears only the tide.
- **Engineering quality.** [Seat lifecycle](../serve/room.py), [capability separation](../serve/http.py), [restartable archive pairs](../serve/library.py), [browser checks](../tools/walkthrough.py), [full-room proof](evidence/capacity.json), [game kit](../sdk/README.md) and [worker cleanup proof](evidence/worker/proof.json).
- **Provenance.** The [project history](guide.md#what-we-built-during-the-virtax-holiday-hackathon) distinguishes the new app and worker extension from upstream dependencies.
