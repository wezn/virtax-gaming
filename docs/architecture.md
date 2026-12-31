# How a playtest branches

The unit of sharing is a **running guest at an input boundary**. The creator decides when to share. The game has completed its current update and presented its final frame. Each player then supplies their own input. No random perturbation is needed to make copies diverge.

```text
                         one private ARM64 worker
                  ┌────────────────────────────────────┐
  Creator ── S ──►│ Source VM ── capture ─► start A    │
     ▲            │     │                     │         │
     │            │   resume      ┌───────────┼──────┐  │
     │            │               ▼           ▼      ▼  │
     │            │             Nova         Pip   Echo │◄── game inputs
     │            │                           │         │
     │            │                       capture B     │
     │            │                           ▼         │
     └── takeover │◄───────────────── restore B         │
                  │                                     │
                  │   restore A ── same steps ─► verify │
                  │   restore A ── gate patch ─► verify │
                  └────────────────────────────────────┘
```

## VM and GPU path

1. [The worker adapter](../serve/virtax.py) authenticates to the installed Virtax service at its local API. It reserves names in a per-studio lease before creating resources. A private network has `vgpu`, `virgl` and `display` enabled with outbound internet disabled. The game and offline Mesa archive enter over the local `vx` file API.
2. The Linux guest uses Mesa, GBM and EGL on a virtio-gpu PCI device. GL draws land on the host GPU through VirGL. [The presenter](../game/platform.c) blits into a GPU buffer that DRM can display directly. It releases the previous buffer after the page flip. This avoids recording a CPU upload of every animation frame in the graphics journal. The host reads the virtual monitor from the renderer's local control socket. No desktop, editor, OBS process or chat client is captured.
3. The guest publishes a numbered reply with the simulation observation and the CRC-32 of the final packed RGB page. [The game driver](../serve/game.py) serializes action and capture with one lock per VM. It checks early for the first change and then targets 60 samples per second during motion. The reply can arrive while the monitor still shows the preceding animation frame. The driver waits for the page checksum to match before committing the move. A persistent mismatch prevents capture and requires restoring the copy. For older hardware builds without this marker, the driver takes two matching reads at least 40 ms apart. Rebuild with the current SDK for the explicit check.
4. Before capture the adapter checks the renderer’s checkpointability. Virtax pauses the guest to capture memory, vCPUs, devices, disks and GPU sidecars, then resumes a running source. This uses the fork’s format-4 display support. [The renderer](https://github.com/wezn/virtax-arm64/tree/9e58fa61be2a9f04b1cec695e9e73a4f6d2aa173/worker/gpu/virgl) reconstructs GL resources from a bounded command journal. This is an API-level graphics checkpoint. The host’s physical GPU is shared.
5. Each clone gets a fresh worker identity and private disk. Inside the guest, the original process ID and per-process random nonce must match, as must the GL renderer, simulation state, observation fingerprint and SHA-256 of the full 1280 × 720 PPM monitor. The digest covers the raw monitor before any browser encoding.
6. The worker serializes catalog mutations. The room warms its seats in sequence and publishes the invitation only after every copy passes. A failed prewarm closes the partial room. Each player subsequently runs independently. One viewer’s HTTP input never chooses a VM name or path.

A checkpoint supplies the starting point. Forking supplies several simultaneous writable continuations. The second capture preserves what a viewer actually did. Copying inputs alone works when the program can reconstruct every relevant state transition. That is useful for Neon Quay’s portable regression. A developer using the native kit can also inspect a returned process when reconstruction is unavailable or an input replay disagrees.

### Keeping scrolling windows playable

The [window adapter](../sdk/window.c) uploads changed tiles from a private X11 window into a VirGL texture. Even a one-pixel camera pan can change almost the entire 3.5 MiB texture. Repeating that upload can exhaust the worker's 512 MiB graphics journal within two moves. Smaller network updates alone cannot prevent this.

Once uploads reach 32 MiB, the adapter renews its own GL context at the end of the move. The game stays paused with its display and memory intact. The old DRM file keeps the current picture visible until the new context presents a fresh copy of the window. Closing that file lets Virtax retire the old presentation resources. The normal monitor checksum still has to match. This mechanism depends on having the complete source picture available in X11. It leaves game-owned GL contexts and native kit games alone.

## How the browser displays a move

The player, studio and OBS view request `?frames=png&pan=1&webp=1` on their live sockets. Each monitor starts with a full 1280 × 720 PNG. Each move starts with the last verified board as its reference. The server compares the sampled picture with that reference and sends a rectangle covering the changes. Sparse rectangles can leave unchanged pixels transparent. When every 2 × 2 block is identical, the server can send one sample per block after checking that expanding it recovers every colour and alpha byte.

Small crops can use lossless WebP, including a binary transparency mask for pixels that match the reference. The encoder spends extra effort on sprites up to 32,768 pixels. Larger areas use faster compression, switching to PNG above 98,304 pixels for ordinary crops or 262,144 pixels for packed strips. These choices preserve every visible colour. A WebP decoding failure makes the browser reconnect with `?frames=png&pan=1`. The first picture then restores the entire monitor and subsequent crops stay in PNG for that tab. Reconnecting never submits a move. JPEG thumbnails for intermediate pictures are only encoded when a legacy viewer needs one.

When a camera scrolls, matching rows of pixels can suggest a whole-pixel offset. The server shifts a copy of the reference by that amount and compares **every pixel** with the new image. It sends corrections for newly revealed edges, stationary overlays and independent motion. If two groups of corrections are far apart, the server can remove one completely unchanged band and send the two strips in a single image. The receiver draws them on either side of that gap. A wrong prediction can cost bytes but cannot change a displayed pixel. A viewer without `pan=1` receives a full PNG for these frames.

On a long pan the newly exposed strip gets wider with each step. Once the sum of the exposed edge areas reaches 15,000 pixels, the server can use that camera position as the reference for subsequent pictures. It does this at most eight times per move to limit the number of dependencies. These positions are for display only. Captures and the next move still use the verified landing.

The browser keeps a reference picture and the latest packet per monitor. A region carries its top-left position, integer scale and a flag telling the browser when to use the previous packet as the new reference. A slow decoder can skip intermediate poses and still rebuild a camera position or landing it never displayed. The live canvas stays at native resolution while CSS fits it to the window.

The [channel on the server](../serve/stream.py) tracks those same two pictures. A viewer who joins during a move gets a full PNG of the current view. If that viewer or a slow writer missed a camera position, the server can compute a fresh crop from a picture delivered to that socket during the same move. Other viewers keep using the shared updates. A scene with no matching reference gets a complete picture. Removing the channel or closing the socket releases its references.

Sockets without the parameter retain the original 640 × 360 JPEG format. Saved thumbnails and lobby posters also use JPEG. A playable restore reads and checks the guest display again.

## Why the graphics state changes the answer

[Neon Quay](../game/main.c) evolves two integer textures in [a GL shader](../game/tide.frag). At takeoff the game samples height and foam for a signed wind term. Dash speed in pixels per simulation step equals `11 + power / 5 + wind`. The player starts at 112. The locked interval, including the robot’s hitbox, is [366, 386].

In [the recorded case](evidence/neon/download.json), the creator stirs the tide four times. At tick 58 the 85% move travels 25 pixels per step. It jumps from 362 to 387. The original rule tests only the endpoint and lets the robot cross. [The replacement](../game/gate.c) checks whether the whole segment intersects the locked interval.

Restore the same tick and clear both textures without changing the robot or the code. Wind changes from −3 to −2. The robot now travels 26 pixels and lands at 372 inside the gate. This control changes a physical input to the simulation. It demonstrates why keeping only the visible robot position would give the wrong result.

The game samples a field checksum for verification and erases the readback buffer. The game has no texture-loading save path. A sufficiently complete custom save system or faithful deterministic replay can also solve this particular small game. The benefit of using Virtax is that the playtest service can fork and hand back the running graphics process through the same interface across games.

## Trust and admission

[The HTTP gateway](../serve/http.py) separates the studio listener from an optional viewer-only listener. The UI is locally bundled and uses no tracking, third-party scripts or remote fonts.

| Capability | Authority |
| --- | --- |
| Creator | Private studio state, source actions, room administration, takeovers, tests and explicit local retention |
| Viewer invitation | Admit or resume one browser seat. The invitation never authorizes game commands. |
| Lobby link | See an explicitly listed round and request entry. A kept link can reopen the waiting page after a restart. |
| Seat ticket | Only its own game and fixed inputs, a retry, a note with a returned run, or leave |
| OBS | Separate local read-only socket with the source and up to eight player monitors, or a creator-selected pair of review screens |

Tokens are random URL-safe credentials. The app strips URL fragments into tab storage, uses a bearer header for HTTP and sends a socket credential in its opening message. TLS belongs on the viewer origin. Browser frames never carry worker credentials. The kiosk-style wall has no administration route, control surface or player notes. Only a creator-selected QR card contains a public play invitation. It expires from the wall after two minutes.

Keeping the lobby is optional. A [private file](../serve/lobby.py) stores the waiting link separately from recovery records and backups. Loading it requires the same studio port, viewer origin and backend. The studio creates a fresh management ID on each activation. A listed room needs a separate temporary entry token. That token and the room listing disappear after a restart.

- Rooms last 45 minutes by default. By default three players can play, with twelve more in a FIFO queue. A queued player sees the shared image. A seat lasts at most eight minutes. A disconnected player has 45 seconds to reconnect. A returned run holds a seat for up to another 45 seconds.
- [Room operations](../serve/room.py) use per-seat locks. Reporting, retry and releasing cannot interleave on the same seat. A released, used seat is replaced from the shared capture before another player enters. The creator can retry a failed replacement without closing the room. Up to six returns can be live at once, including captures in flight. Only the creator can free a place. The studio serializes creator operations.
- Each WebSocket has an independent writer and a notification flag. Frame updates coalesce while the writer is busy. A state message lists the channels that will follow and any region metadata. The first binary byte selects a display channel. The remaining bytes hold the image. The browser applies the batch after decoding all listed pictures and discards any partial batch on disconnect. Only the private studio and read-only wall can see multiple channels.
- The browser can retry a lost action response once with the same random request ID. A bounded two-minute receipt cache per credential handles overlapping and completed requests. A different action cannot use that same request ID. A lost join reply can reclaim the unanswered ticket with its original random join ID until the first successful authentication. After that point, the player must present their ticket.
- The grid continues to show the players while the creator opens a private report. **Show on stream** switches the OBS socket to two channels. During a takeover those are the immutable return and the current game. During tests they are the two trials or the returned board and its replay. The server builds a separate message from the player alias and selected observations. Notes, report IDs, archive metadata, worker names and credentials never enter this message. The creator can return to the grid even while a test holds the studio busy. Changing reports clears this choice.
- Guest commands are fixed, numeric arguments are validated, and the Python process owns the local worker authorization. No browser endpoint accepts a guest executable, shell script, uploaded archive, patch path or arbitrary worker request.
- This is one trusted operator on a development worker. Native guest GPU processing, copied in-memory credentials, external network sessions and multi-tenant scheduling are outside the safety envelope. An invitation can be forwarded. Choose the audience, keep secrets out of the game guest, and limit proxy traffic.

## Replay and retention

The return and the replay have different jobs. The first opens **B**, including the game’s already progressed state. The second uses independent restores of **A**, checks the replayed result against B, and can report drift without invalidating B.

Neon Quay reproduces the observed failure on the original rules before testing a compatible `gate.so` loaded into a second copy. The native implementation runs the same collision loop over 19 powers for the rule sweep. Only the reported power is animated on each branch. The optional third copy clears the GPU field as a control. An arbitrary replacement executable would need its own compatible fixture.

[The test driver](../serve/cases.py) can also start a fresh Neon Quay process, recreate the pulse prefix, validate the initial observations and run the downloaded case. A JSON fixture is a strict data format. It cannot supply executable code. A cross-renderer run reports pixel differences separately because rendering can vary across drivers. The live restore and original replay checks on the same worker require exact pixels.

The general kit replays button IDs at their recorded turns from the live snapshot. A fresh hardware boot can create a different board. The downloadable trace is an observation record. To resume later, keep the **two** snapshots. [The private library](../serve/library.py) streams native Virtax archives locally, publishes their directory only after both writes finish, and verifies the displays again when opening them. The viewer has no archive route.

Games can opt into [replay from a fresh boot](replay.md) by declaring `variant-v1`. The runner records a 32-bit initial game variant in its private status. A creator can download this value with the source inputs, player inputs and assertions. The test runner starts a new process with the specified variant and fresh process identity. It checks the shared observation before evaluating the expected result. Hardware handback and takeover still use the original snapshots. A fresh replay never substitutes for an unverified restore.

Ending the room discards its live snapshots and VMs. Stopping the studio removes the source, its reset point and the network. The installed worker keeps its normal image cache. A filesystem lease protects active sessions. `./ptm clean` uses the recorded worker identity and exact names to recover from a crashed process. Deliberately retained runs use a separate directory and survive cleanup.
