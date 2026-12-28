# Play This Moment · release scope

A creator is live, testing an unreleased game. They suspect a new dash can slip through a locked gate. One link lets several viewers try **the same running scene** without a download. The developer can open the exact session a viewer returned, keep playing it and turn its input into a regression test.

## Demo contract

1. Launch a trusted native Linux game inside a dedicated ARM64 Virtax VM with a virtual monitor. Keep the editor, OBS, accounts and chat on the host.
2. Disturb the tide, then share. Pause at an input boundary, capture once and prepare three independent VMs. Only hand out a seat after checking the process identity, tick, GPU field and first monitor frame. Keep the source usable.
3. Play from a browser using the guest's actual frames. A fixed command protocol is the only input path. No VM administration, raw guest shell, code uploads or game binaries in the viewer.
4. Handle a full room, retries from the shared point, reconnects, expired invitations, revocation and cleanup. Give the creator a live view of the attempts.
5. A viewer can return their current game. The creator can take over a private copy of that exact state. Keep the original starting point for repeatable tests.
6. Replay the recorded power from the shared start. Prove the old gate fails, then load a compatible native collision rule and repeat. Check the whole input range. Let a developer run the exported case from the command line.
7. Show a real run, document measurements, provide a short recording and give judges reproducible instructions. Keep the repository private until the owner decides to publish.

## What this build targets

One trusted, purpose-built original game with an explicit input boundary. Its evolving GPU state affects the flight. The game supplies gameplay operations and an observable assertion. Virtax supplies the save, clone, display and restore. A share link works in any chat. The operator chooses how to provide network access. Start on loopback.

## Boundaries

No arbitrary game upload, credentials in clones, Twitch account integration, audio broadcasting, authentication provider, always-on public deployment or claim of universal replay. This is a discrete-action game. Realtime shooters would require a different media and controller path. A full executable change needs a compatible fresh fixture. A restored VM contains the old executable.
