# From checkout to a playtest

Start with the software demo on Linux. You can play, send a run back and replay a test without KVM or a GPU. Only the [hardware path](#2-prepare-the-real-worker) needs a Virtax worker.

## 1. Build the games

Use Linux with a C11 compiler, Make, Python 3.12 or 3.13, [uv](https://docs.astral.sh/uv/), the EGL and OpenGL development headers, Linux DRM headers and Mesa. On Ubuntu 24.04 you can install the prerequisites as follows. The app never installs host packages.

```sh
sudo apt-get update
sudo apt-get install git pipx build-essential linux-libc-dev libdrm-dev libegl-dev libgl-dev zlib1g-dev \
  libegl-mesa0 libgl1-mesa-dri libgbm1 libopengl0
# Skip these two lines if uv is already on your PATH.
pipx install uv
export PATH="$HOME/.local/bin:$PATH"
```

Use your normal user account. Skip the first two commands if you already have a checkout.

```sh
git clone https://github.com/wezn/virtax-gaming.git
cd virtax-gaming
./ptm play
```

The first launch checks that Mesa can create a headless OpenGL 3.3 context, installs the locked runtime dependencies in `.venv` and builds the games. Keep network access available for this step. If a download is interrupted, run the same command again. Subsequent launches check the runtime without removing development tools. Run `make setup` to install those tools.

### If the studio does not start

- Run `./ptm doctor --local`. This compiles a small program and prints the actual software renderer without installing Python packages or starting a server. Plain `./ptm doctor` is for the GPU worker.
- If `uv` is missing after using pipx, run `pipx ensurepath` and reopen the terminal. If the build fails, install the headers and runtime libraries above.
- If the default port is busy, use `./ptm play --port 7851` and `./ptm link --port 7851`. Keep the terminal running while you play.
- If you are connected by SSH, [forward the studio port](#3-stream-from-a-different-computer) before opening the link.

### Practice in one tab

Open the private studio link printed in your terminal. For a background or redirected process, run `./ptm link` in a second terminal. Every new studio process has a new private link.

**The challenge.** Collect all three stars and reach the portal. The tile you leave disappears, so every choice changes what you can do next. Choose **Try as player** for your own copy in the same tab. The studio prepares a pass-only room. The original board stays independent. A connected OBS view can still show this practice round.

**Experiment.** Tap a neighboring tile, use the arrow keys or press a direction button. In `./ptm play`, **Undo** (Z) restores your previous position. **Try again** (R) restores the board as it was shared. You have up to 16 moves per route and 32 inputs per turn, including moves you undo. A blocked direction uses an input. The board stays the same when you try again.

**Pass it on.** Choose **Send run** any time after your first move. Only the route you keep goes into the replay. Your note is optional. In solo practice, **Continue in studio** opens the exact position you sent. You can undo your own moves up to the handoff. For a finished game, **Review in studio** lets you replay it. You can also open the return later from **Returned runs** while the room stays open.

**Change the puzzle.** End the room before sharing a different start. **Restart** keeps the layout. **New board** changes the star placement. Each new `./ptm play` session starts on a fresh board.

If you go back before sending, choose **Try as player** again for a fresh turn. When the tab cannot keep a session or already holds a seat, the studio offers **Open player** in a separate tab. Keep the studio tab open and use **Returned runs** there to take over.

To try a queue, choose **Create local link** or press **S**. **Open player** opens a separate tab. The default setup has three seats, so a fourth player waits. Reloading a tab tries to resume its turn. A private window helps if your browser duplicates tab storage.

For development, `./ptm preview` opens Neon Quay and `./ptm preview --game .build/startrail` opens a fixed Startrail board. Tapping a tile, **Undo**, **New board** and the direct practice handoff are specific to `./ptm play` in a source checkout.

Both local commands run native games as your user with Mesa software rendering. They reconstruct the chosen board and input history on restore. Use only trusted builds. The hardware workflow below also tests GPU VM snapshots.

Stop with Ctrl-C or `./ptm stop`. Use `--port N` consistently for non-default studio ports.

To develop a game in a separate directory, [create an SDK project](../sdk/README.md#start-a-project) with `./ptm new-game ../my-game`. It includes a working puzzle and a replay test.

For an existing Pygame, LÖVE, Godot 3, Godot 4 Linux or Web export, HTML5 or native Linux project, see [Bring a Linux game window](windows.md).

## 2. Prepare the real worker

**Already have the GPU worker?** Set `VIRTAX_SRC` to the pinned fork, skip installation and run the commands under **Launch on Virtax**. The app never reinstalls the worker or restarts an existing service.

The verified host ran Ubuntu 24.04 on an NVIDIA GB10, ARM64 Linux 6.17.0-1031-nvidia with KVM, GPU driver 580.173.02 and the CUDA 13 toolkit. Use a dedicated development host. You need access to KVM, TUN/TAP, vhost-net and the matching `virtio_gpu` module, with a user systemd session. Follow the fork’s [worker setup](https://github.com/wezn/virtax-arm64/blob/bda7a6b8a40a0264e930e698a6f233fb59a08133/worker/local/README.md), [GPU build prerequisites](https://github.com/wezn/virtax-arm64/blob/bda7a6b8a40a0264e930e698a6f233fb59a08133/worker/gpu/BUILD.md#build) and [VirGL build notes](https://github.com/wezn/virtax-arm64/blob/bda7a6b8a40a0264e930e698a6f233fb59a08133/worker/gpu/virgl/README.md#build-and-install). The build also needs the repo's Rust toolchain, GCC/G++, pkg-config, curl, unzip and zstd. The upstream tools script stages pinned Go, bpf-linker, Node and Bun under the worker checkout.

For a new compatible host, arrange the two checkouts as siblings and build the worker first.

```sh
# Start in virtax-gaming
(
  set -e
  git clone --single-branch --branch main https://github.com/wezn/virtax-arm64.git ../virtax-gpu
  cd ../virtax-gpu
  git checkout --detach bda7a6b8a40a0264e930e698a6f233fb59a08133
  worker/local/prepare-tools
  worker/local/build
  worker/local/install --gpu --virgl --prebuilt
  systemctl --user start virtax-gpu
)
```

To test the checkout without replacing an existing worker, stop after `worker/local/build` and run [`worker/local/check-gpu --prebuilt`](https://github.com/wezn/virtax-arm64/blob/bda7a6b8a40a0264e930e698a6f233fb59a08133/worker/gpu/README.md#run-the-demo). That check creates disposable VMs on a compatible GB10. It leaves the installed service alone.

The worker installer is a separate host administration step. Review the fork’s instructions before running it. Only an operator should install or upgrade the worker. The server and game commands below run without sudo.

The pinned worker lets a monitor-only guest start and fork without reserving an idle CUDA context for each copy. The worker still needs an NVIDIA device and driver. A game that opens a compute session needs enough GPU memory at that point. Install the keeper and backend from the same revision. Keep older worker builds available for their existing checkpoints. Test recovery on a copy before upgrading a host that holds valuable points.

### Launch on Virtax

```sh
# From virtax-gaming
export VIRTAX_SRC="$(realpath ../virtax-gpu)"
./ptm setup
./ptm doctor
./ptm run
```

`setup` prepares the Python environment and both native games, then asks the fork’s pinned staging script for Ubuntu's signed ARM64 Mesa package set. This requires network access on the host for the first download. The cached guest archive is about 79 MiB. The worker also needs the Ubuntu 24.04 image available locally or access to the registry on first use. The guest installs Mesa from the staged archive with internet disabled. `doctor` checks the files and the worker's advertised capabilities. `./ptm prove` verifies an actual hardware run.

For Linux game windows, run `./ptm setup --windows` on the worker. This adds an optional 59 MiB package archive beside the Mesa stage. The host resolves the dependency list against the same signed Ubuntu snapshot. The guest installs only its selected profile and common display dependencies. The native kit continues to use the original Mesa archive alone. Run `.venv/bin/python -m tools.stage --verify --windows` to check both cached archives offline.

For an [offline HTML5 game](windows.md#bring-a-browser-game), run `./ptm setup --web`. The WebKitGTK layer is separate and about 92 MiB. To prepare or verify all profiles, include both `--web` and `--windows`.

If you launch several builds on the same worker, [prepare a clean game runtime](windows.md#prepare-a-runtime-for-repeated-launches). For example, `./ptm runtime prepare pygame` installs Pygame once. Later launches fork a private guest from this archive before the game is uploaded.

The app requests two vCPUs and a 1.5 GiB disk per VM. Each VM uses 768 MiB of RAM except for the Godot 4 Web profile, which uses 1 GiB. A complete test may temporarily run the source, three seats, a takeover and two test copies together. Allow additional space for the initial snapshot, the room capture, the returned runs and transient replacements. Start with several tens of GiB free. The UI estimates disk use before keeping a pair.

Use `./ptm doctor --seats 8` to check the worker without starting a game. Startup budgeting allows 1 GiB of available memory and 2 GiB of free disk for each guest, 1 GiB of memory for overhead and 3 GiB of disk for each capture. A new three-seat room budgets for four guests and two captures, or 5 GiB of available memory and 18 GiB of free disk with the default 4 GiB reserve. The eight-seat figures are 10 GiB and 28 GiB. A protected room reuses its two existing checkpoints. The installed preflight accounts for this when checking a recovery.

The estimate covers opening the room. Allow another 3 GiB per return, more space for optional archive pairs and spare memory for review copies. Resource use can change between checking and sharing. With only the source open, **Studio health** estimates how many seats fit now. The studio rechecks available resources before restoring the player copies.

| Option | Meaning |
| --- | --- |
| `VIRTAX_SRC` | Worker checkout. Defaults to the sibling `virtax-gpu`. |
| `VIRTAX_HOME` | Installed profile, normally `~/infrastructure/virtax-gpu`. Contains private worker credentials. |
| `VIRTAX_MESA` | Directory with `manifest.json` and `guest.tar`. Defaults to `$VIRTAX_SRC/worker/gpu/.build/mesa`. |
| `VIRTAX_IMAGE` | Compatible ARM64 Ubuntu image, default `docker.io/library/ubuntu:24.04`. |
| `PTM_STATE_DIR` | Absolute, private directory for studio keys, worker leases and archives. Defaults to `.local` in the checkout. Use the same directory for all operator commands. |
| `PTM_LIBRARY_GIB` | Maximum total size of stored VM archive pairs, default 64 GiB. |
| `PTM_RESERVE_GIB` | Free space to keep on the host, default 4 GiB. |
| `--game DIRECTORY` | Trusted SDK game. Omit it for Neon Quay. See [the kit](../sdk/README.md). |
| `--also-game DIRECTORY` | Add a trusted build to the Games list. Repeat for additional builds. |
| `--minutes 45` | Lifetime of each shared room. Accepts 1 to 180 minutes. |
| `--seats 3` | Number of verified player copies to prepare, from 1 to 8. Every copy is a VM in hardware mode. |
| `--queue 12` | Number of waiting places, from 0 to 64. Set to 0 for no queue. |
| `--turn-seconds 480` | Play time from the start of a turn, from 60 to 1800 seconds, capped by room lifetime. |
| `--ready-seconds 0` | Queued players start automatically by default. Set 10 to 120 seconds to let them accept or pass a seat. |
| `--max-per-ip 0` | Optional limit on concurrent viewers from one address. Set to 1–72 only behind the supplied viewer proxy. |
| `--port 7850` | Loopback studio listener. |
| `--viewer-port 7852` | Separate loopback listener for viewer traffic only. |
| `--viewer-url https://play.example.com` | Public HTTPS origin used for generated play links. Requires the separate viewer port. |

## 3. Stream from a different computer

Keep the game on the worker. With SSH access, forward the studio port to the machine running your browser and OBS. Choose an unused local port equal to the one you give `./ptm run`.

```sh
# Run this on your streaming computer
ssh -N -L 127.0.0.1:7850:127.0.0.1:7850 your-worker
```

Get the studio URL with `./ptm link` on the worker. For OBS, choose **Stream setup → Set up OBS → Copy OBS link** or run `./ptm wall`. Add that private URL as an OBS Browser Source at 1920 × 1080. Before sharing, it shows the source. With an active room it shows the source and players in a grid. The view has a distinct read-only credential. Keep the studio, OBS and worker URLs out of chat.

With an HTTPS viewer origin and a public play link, choose **Link options → Show QR in OBS**. The grid switches to the original shared image, challenge and a scannable invitation. The code is generated locally. It grants the same access as posting the play link in chat. Select **Back to grid** to hide it early. It also disappears after two minutes, when you open a return, pause joins, change access or reset links. Hiding the code does not revoke it. If you record the stream, reset the link before publishing the recording. A pass-only room has no QR option.

For a reusable waiting link, choose **Lobby → Show lobby QR** on the HTTPS setup. Between rounds, this shows the current game with a code for the waiting page. In a listed round it shows the original starting position, challenge and the same lobby code. Scanning takes no seat. Use **Hide lobby QR** to cut back early. The code clears after two minutes, when you start another room or when you hide the listing. The waiting link itself remains valid. Close the lobby to retire it, especially before publishing a recording of a kept lobby.

### Show a bug and its fix on stream

1. Open a returned run in the studio. OBS stays on the grid of four monitors while you read the note.
2. Select **Show on stream**. The left image freezes the player’s return. The right image follows your next move. The same OBS source now follows the review tabs and replay buttons.
3. In Neon Quay, choose **Test patch** for the original and patched gates, then **Replay without tide** to compare the restored and cleared water. In Startrail, use **Replay moves** to compare the returned board with the replay.
4. Select **Back to grid** at any time, including during a replay. **Back to studio** also restores the grid. Each return starts private. Reopened local archives have no presentation control.

Use the OBS view for your recording. Capturing the studio window itself would expose notes and private controls.

## 4. Invite remote viewers

Both listeners bind to 127.0.0.1. A default link works on the same computer. For a remote audience, use a dedicated HTTPS origin with a reverse proxy on the worker and forward **only the viewer port**.

```sh
./ptm run --viewer-port 7852 --viewer-url https://play.example.com
```

A minimal [Caddyfile](../deploy/Caddyfile) is included. Replace the example hostname with one you operate. If Caddy already manages your web server, integrate the site block into its configuration. For a standalone Caddy instance with access to the appropriate ports, the equivalent foreground command is below.

```sh
PTM_HOST=play.example.com PTM_VIEWER_PORT=7852 caddy run --config deploy/Caddyfile
```

Caddy handles [WebSocket upgrades and the original Host header](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy). Check [automatic HTTPS prerequisites](https://caddyserver.com/docs/automatic-https/) for DNS and ports. Keep the host, protocol and port of `--viewer-url` identical to the address viewers use. TLS terminates at the proxy. Avoid request-body and authorization-header logging. Add your own perimeter access controls and traffic limits before inviting a large audience. This is a bounded playtest for trusted builds. No hosted tenancy or public capacity guarantee is included.

Press **S** or **Share with chat**. After verification, copy the **player** link into chat. The CLI equivalent is `./ptm share`. The fragment after `#` must survive the chat platform's link handling. Test from a second browser. Anyone with the invitation can enter until the room ends or fills. End the room to revoke its invitation and all seats.

Before inviting players, check the live proxy with [`./ptm check-viewer --require-https`](operations.md#check-the-viewer-site). To rehearse on loopback without DNS, use `.venv/bin/python -m tools.proxy_test --hardware` with Caddy, OpenSSL and the Playwright browser installed. This uses a temporary self-signed certificate and a disposable test port. Only the isolated test trusts that certificate.

Add `--constrained` to exercise a viewer reconnecting after the test drops the connection with a report open. Add `--encoded-qr` with FFmpeg and libx264 installed to decode the waiting link, listed lobby and direct play link from compressed video frames. The network rehearsal runs entirely on loopback. Omit `--hardware` for a software rehearsal. Follow the [stream checklist](stream.md) to test the real viewer path before sharing the lobby.

## Pin one link for the stream

Choose **Lobby** in the studio toolbar, then **Create lobby link**. Give this link to chat or attach it to your existing `!play` command. Use an HTTPS viewer origin for remote players. Link previews and spectators on the lobby page occupy no game slots. The page checks for updates every few seconds while visible. It displays a waiting message until you list a round.

If many people arrive together, a preview may load later. Viewers can still join when the play button is active. If seat counts are out of date, the page waits for fresh availability before enabling the button again. It never enters a round automatically.

1. In the studio, choose **Share to lobby** to prepare the current position and list this round as soon as all copies pass verification. To check the round first, use **S** or **Direct play link** and then **Lobby → List this round**. Once the round is listed, **Copy lobby link** gives you the pinned link. **Link options** still has the single-round link. Each round needs its own listing decision. Pass-only rooms cannot be listed.
2. Visitors see the game title, challenge, original starting image, available seats, queue count and time left. They choose **Play this moment** or **Join the queue**. Admission limits still apply. Their game can appear on stream.
3. **Pause joins** keeps the listing in place and blocks entry. **Hide round** retires the lobby’s entry to this round. It preserves direct play links, single-use passes and current tickets. **Reset links** or changing the room’s privacy also hides the round. A hidden listing may remain visible until the next refresh. The server checks the selected round again at entry.
4. After sending a run, viewers who came through the lobby can choose **Back to lobby**. In browsers with tab storage they can wait for the next round or opt into another turn. Returning to the lobby takes no seat. End the round and list the next one when you are ready. **Close lobby** retires the pinned link permanently. By default a restart closes it, even when recovering a protected room.

To survive an interruption, choose **Lobby → Keep across restarts → Keep link** or run `./ptm lobby --keep`. The URL stays the same. Anyone with that link can see future rounds you explicitly list. A viewer who left the lobby tab open can wait through a restart. The studio restores only the waiting page. Old round listings, player tickets, creator and OBS URLs expire. A recovered room starts private and paused. Check your game before opening it to chat and listing it again.

The studio saves one private `lobby-PORT.json` file in its state directory. Keep the same studio port, viewer origin and backend. If the address or backend changes, or the file is damaged, the studio leaves that saved link inactive and offers temporary lobbies. To revoke a saved link while stopped, run `./ptm close-lobby --offline` with the original studio port. Close a kept lobby before rolling back to a release without this feature. A full `./ptm rekey all` also removes the saved link. Changing the OBS link alone leaves it in place.

The local commands below can be used from an operator console. Both `ptm lobby` and `ptm share --lobby` print the same waiting link. Never publish a creator URL or the output of `ptm status`.

```sh
./ptm lobby          # Create or retrieve this studio's lobby
./ptm lobby-qr on    # Show the waiting link on stream for up to two minutes
./ptm lobby-qr off   # Hide it early
./ptm share --lobby  # Prepare a new room and list it after verification
./ptm list-room      # Alternatively, list an existing open room
./ptm hide-room
./ptm close-lobby
```

## Switch games between rounds

End the current room and close any saved review. Select **Games** beside the OBS control, choose a build and confirm **Start game**. The studio and OBS keep the old game until the next build starts and the studio captures its opening frame. A successful switch releases the old source and its undo point. Saved runs, results, the OBS source and the lobby link remain available. Share and list the next room explicitly when you are ready.

The two examples are available by default. To compare builds with the same title, check the build ID displayed in the picker. The host can approve up to eight distinct builds including the examples. Each extra directory must contain a trusted [kit game](../sdk/README.md).

```sh
./ptm run --recover --game /path/to/current-build --also-game /path/to/previous-build
# In a second terminal, between rooms
./ptm games
./ptm switch-game BUILD_ID
```

Use a full ID or a unique prefix of at least eight hex digits. The studio checks each build against its approved bytes before switching. Keep directories named at launch immutable. The browser cannot supply a filesystem path or upload an executable.

A fresh start opens the configured default. If the studio stopped with a protected room open after a switch, keep the default and the selected build available. The studio uses the saved build identity to reopen that room. A missing or changed build prevents recovery. Restore the original files and try again.

## Stage a build while streaming

When a fix is ready, use the host account to approve a local [kit build](../sdk/README.md). Run these commands from a second terminal. They work with either GPU or preview studios. Specify `--port` when using a different studio port.

```sh
./ptm stage-game /path/to/finished-build
./ptm staged
# Between rooms, after checking the build in Results
./ptm switch-game BUILD_ID
```

Only stage trusted native programs. The studio copies the executable, manifest and declared assets into a private directory, verifies their combined build ID and then lists the build in **Games**. It does not launch it. Staging can run while players use the previous build. Rebuilding in the original directory leaves the approved copy unchanged. Stage the new output again to add another version. The studio accepts eight distinct builds including startup choices and both examples.

Use **Results → Run tests** to [check the new build](replay.md#run-saved-tests-in-the-studio) before showing it. Approval or removal updates an open game picker and the compatible test builds. A pending confirmation may need a fresh selection. Staged builds persist under `$PTM_STATE_DIR/builds-PORT` and are available to the studio on that port after a restart. Keep original artifacts separately. The [saved-game backup](backup.md) excludes staged executables.

`./ptm unstage-game BUILD_ID` permanently deletes one staged copy. First switch away from it and finish any protected room that uses it. A build configured at launch remains available from its configured directory. Previously collected results and saved runs stay on disk.

With the studio stopped, `./ptm stage-game DIRECTORY --offline` and `./ptm unstage-game BUILD_ID --offline` take the studio's exclusive port lock. Use these commands to recover a missing build or remove a damaged, unused copy listed by `./ptm staged`. The offline command cannot know all the next launch's extra builds. Run preflight with your intended profile to check the combined limit. If a protected build is damaged, preserve the existing files and restore the exact approved bytes from the original trusted artifact. The studio refuses to delete the build referenced by that room.

## Controlling admission

Viewers can open **What’s shared?** in the queue and during play. The OBS view can show their assigned name, game and progress. The app does not capture the viewer's desktop, camera or microphone. Sending a run lets the creator play it, keep a copy and make a test from its inputs. Notes are visible in the private studio and can be saved there. They stay out of OBS, test ZIPs and JUnit. Leaving a room does not erase saved copies.

For a long queue, start with `./ptm run --ready-seconds 30`. An open seat still starts immediately. Someone who waited in line sees **Start my turn** or **Pass seat** with a countdown. A pass or timeout releases that clean copy to the next person, even with the tab open. The play timer starts on acceptance. The room deadline and normal disconnection limit still apply. A missed offer ends that ticket, so someone admitted with a private pass will need a new one.

**Room controls** shows **Waiting to start** and the remaining time. A reload can resume an offer without resetting the countdown. Extending a room allows the remainder of an offer that the room deadline cut short. The extra two minutes for a turn apply only after the player accepts. Leave the setting at zero for instant handoffs.

With an HTTPS viewer site, **Share with chat** gives anyone with the link a chance to join. On supported devices, **Share…** opens the system share menu for a public play or lobby link. The private OBS link and single-use passes have separate copy buttons. **Start privately** prepares the same copies and creates one pass. With no room open, `./ptm pass` does the same thing. With a room open, the command creates a pass without changing the admission policy. Copy each pass when it appears and give it to one person. Passes expire after ten minutes or when the room ends. A full queue or paused room leaves a pass unused. Whoever claims it first gets one seat or queue position.

In **Room controls**, use **Pause joins** (`./ptm pause`) to temporarily stop arrivals, including passes. Existing turns and promotions continue. Select **Resume joins** (`./ptm resume`) to admit people again. **Passes only** revokes the chat link. **Open to chat** makes a fresh one. For local practice this button reads **Create local link**. **Reset links** (`./ptm rotate`) replaces the chat link and revokes every unused pass. Run `./ptm share` to read the new public invitation.

**Room time** adds up to ten minutes to the current round. **+2 min** next to a player gives that person extra time. A turn cannot outlive the room. If the room deadline cut a turn short, extending the room lets that player use their remaining allowance. A room lasts at most three hours and a turn at most 30 minutes. Expired turns and issued passes never get extended. Players see a warning in the last minute, including while writing a report.

If an OBS link was disclosed, choose **Stream view → Replace link** and update the OBS Browser Source. For a disclosed creator key, use `./ptm rekey all` on the host. See [replacing credentials](operations.md#replacing-credentials) for the impact on viewers.

To remove someone, release their seat or remove their queue entry. If they still hold a public link, reset links first. A pass grants a turn to its bearer. It does not prove someone's identity. Reconnecting in the same tab within 45 seconds uses the original ticket and keeps the place in line. Waiting users see the shared start. Writing a report keeps a draft in that tab until submission, leaving or switching invitations.

If a browser prevents tab storage, the active page holds its ticket and draft in memory. Keep that page open and use **Retry connection** if prompted. Reloading or closing it loses those values. Once the turn expires, a new invitation may be necessary.

For a dedicated Caddy origin serving viewers directly, `--max-per-ip 2` allows two simultaneous seats or queue entries per client address. Caddy must **replace** `X-PTM-Client-IP` with the actual connecting address. A missing or malformed header blocks admission when the limit is enabled. The server uses a room-specific value to compare addresses. It never sends addresses to the studio or other users. Leave the limit off behind a shared upstream proxy or for a classroom where everyone shares an address.

To exercise the configured maximum locally, run `.venv/bin/python -m tools.load_test --hardware`. It starts a disposable eight-seat room with 64 waiting players. It measures connection and turn times, verifies a fresh start for the next eight and checks all 72 tickets close. Choose a smaller room when faster sharing is important. The worker prepares one copy at a time.

When people are waiting, the studio can replace a submitted game as soon as the next maintenance pass runs. The player who sent it sees a read-only copy of their own result for up to 45 seconds, even as the next person plays. A room can hold six of these receipts. Additional completed turns wait for a free receipt, departure or timeout. A receipt uses no game VM or queue position and cannot control its old seat.

## Save a start before the stream

On a GPU studio, open a game and play up to the position you want chat to try. Choose **Saved runs → Save a start**, enter a private name and select **Save start**. You can also use the layers button beside **Restart**. The position must be playable and within the game's setup limit. No player needs to join first.

The **Current source** is the creator's game. During a room, **Shared start** is the point that players receive even if the creator has since moved. Saving either one leaves the room, OBS and any undo point alone. The library keeps one VM archive, its monitor image, game information and your private name. Allow several GiB. The [storage budget](#saved-runs-and-upgrades) applies to both saved starts and returned games.

Between rooms, open the same build in **Games**. Choose **Saved runs**, search for the name and check the preview. Select **Use as source** and confirm to replace the game shown by OBS. The studio verifies the archive, process, game state and full monitor image before switching. **Undo switch** returns to the position you just left. **Restart** goes back to the boot position for this build. To share the saved start, edit the challenge if needed and press **S**.

The operator can also run these commands from a second terminal with the same studio port and state directory.

```sh
./ptm save-start "Before the detour"
./ptm save-start "Today's challenge" --shared  # When a room is live
./ptm saved
./ptm verify ID
./ptm use-start ID                           # Between rooms, changes OBS
```

Replace `ID` with the 10-character ID printed by the save command. `use-start` also accepts the ID of a verified returned game and selects its starting snapshot. `review` is for a player return. A saved start has no player or note. Deleting a start removes its archive from the host and leaves games already restored from it running.

Keep the matching build with your [backup](backup.md). A saved snapshot retains the original executable. To test an updated build, use [portable tests](replay.md) instead. Older releases that predate saved starts cannot open or back them up.

## Start the next playtest from a return

In Startrail, make one move and share the room. Have a player move and send a run. Open that return and try one more move in **Takeover**. Choose **Use as source** below the monitor. Check the tick in the confirmation before switching. The source appears on OBS as soon as the studio verifies the new game. The player's note stays private.

The other players, queue and original shared position stay in place. You can still open the original return. When ready, save any results you need and **End room**. Edit the challenge and share the new position. Each player starts on an independent copy. A portable replay for the next room includes all earlier inputs as setup.

**Undo switch** restores the previous source, including its original GPU state. It leaves the current playtest intact. This one-step undo occupies one temporary checkpoint. Restarting the game, switching again or stopping the studio discards the previous undo point. Crash recovery protects a live room's shared start and submissions. Use **Keep run** for a permanent snapshot pair.

The button appears on active kit game takeovers up to move 12. Finished games and longer routes are still reviewable. After a restart, with no room open, select **Saved runs** and choose a saved pair. **Start another playtest** offers compatible, playable snapshots from the same build. Choose **Start** for the original shared position or **Return** for the exact submitted game. The studio verifies the saved pair and checks the loaded monitor before replacing the source. **Open review** keeps the archive private. Neon Quay supports the original saved start. A completed dash cannot start a new dash.

## Saved runs and upgrades

Before the first launch of a long-lived installation, choose a directory outside the code checkout. Run each operator command under the service account with the same setting. The launcher creates an absent directory with mode 0700. If the path already exists it must belong to that account and be private.

```sh
export PTM_STATE_DIR="$HOME/.local/state/virtax-gaming"
export PTM_LIBRARY_GIB=64
export PTM_RESERVE_GIB=4
./ptm saved
```

To move saved games and results, stop all studios and resolve abandoned sessions first. Use the [verified backup and restore procedure](backup.md), then check saved IDs and open a return before removing any original. Do not share live state between workers.

Open a returned game and choose **Keep run** to retain a private copy. The **Saved runs** button lists completed saves. Search by label, note, game or ID. Assign an investigation status and select **Save details**. **Verify files** rereads both archives and compares their SHA-256 checksums. Older saves without checksums can still be opened. The checksums detect accidental corruption. Treat all files in this directory as trusted host data.

After ending the current room, use **Open review**. The review has its own private worker session. The stream continues to show your original source. Close the review to return to the same source. The terminal equivalents are `./ptm saved`, `./ptm verify ID` and `./ptm review ID`. The library refuses to remove or relabel a pair while it is being reviewed. **Delete** or `./ptm forget ID` permanently deletes that saved pair. A quota failure leaves live returns available. No automatic eviction occurs.

## Protect a room during an interruption

Use `./ptm run --recover` to opt in on a GPU worker. It records the shared start, the source reset point, submitted games and their notes on this host. A return is acknowledged only after its recovery record is committed. This uses the worker’s existing checkpoints. It does not duplicate each checkpoint in the saved-run library. Player tickets, invites, unsent drafts, player actions after the last submission and the creator's later moves are outside the recovery record.

```sh
./ptm run --recover --game .build/startrail --port 7850
# From a second terminal, after sharing a room
./ptm suspend --port 7850
./ptm recoveries
./ptm run --recover --game .build/startrail --port 7850
```

On an unexpected process exit, run `./ptm clean` and then the same launch command. Recovery requires the original worker, state directory, port and exact game build. A previously active room opens again from its shared point with a new timer, fresh seats and **joins paused**. Use `./ptm link` and `./ptm wall` for new private URLs. Check the returns, resume joins and issue new passes or choose **Open to chat**. Old credentials cannot resume.

If `./ptm recoveries` shows **expired, awaiting final save**, recovery starts the private studio with zero seats and retries the final batch. It does not reopen play. Follow [the storage recovery steps](operations.md#when-results-cannot-be-saved) if the write remains blocked. Use a release with this recovery format before downgrading.

In this mode, Ctrl-C, SIGTERM and `./ptm suspend` release running guests and retain the recoverable room. **End room**, room expiry during operation or `./ptm stop` normally removes that record and its checkpoints. With [automatic batches](replay.md#automatic-batches), the studio saves the last reports first and keeps the room protected if that save fails. To permanently discard a stopped session without reopening it, use `./ptm discard-session SESSION_ID` with an ID from `./ptm recoveries`. Explicit saved pairs remain independent. A suspended session occupies worker disk until resumed or discarded. Recovery cannot replace backups or reconstruct a lost worker volume.

Run `.venv/bin/python -m tools.restart_test` on a prepared worker for a disposable crash and recovery drill. It uses a separate state directory and stops only the studio it created.

### Recover feedback without the worker

If the studio host still has its private recovery record but the worker is unavailable, you can keep submitted notes and tests. Stop the service first. For a healthy studio with an active protected room, use `./ptm suspend` to keep the record. Use the same account and state directory.

```sh
./ptm recoveries
./ptm recover-results SESSION_ID
./ptm results
./ptm export-results RESULT_ID recovered.zip
```

Use the session ID from the first command and the result ID from the second. The saved batch contains the last recorded submissions, notes, player aliases and verification status. The ZIP includes only distinct input fixtures. A game without the replay contract yields traces. [Back up the private batch](backup.md) to keep the feedback.

Extraction verifies the record under the studio lock. It never starts the game, contacts the worker, deletes checkpoints or reopens the room. Repeating it on the same record returns the same batch. For an older record you may need `./ptm recover-results SESSION_ID --game DIRECTORY` with the exact original build. Older records can lack a stored verdict, which appears as untested. This operation cannot recover playable VMs, unsent drafts or later changes that were never committed to the record.

## Operations and recovery

- Choose the engine badge in the studio for readiness, worker resources and recent activity. `./ptm health` returns the same information as JSON. Exit status 0 means ready, 1 means running but unavailable and 2 means a configuration or transport error.
- `GET /health` confirms the listener responds. `GET /ready` returns 503 during startup, shutdown, worker outages, low disk space or when every seat is offline. Neither endpoint returns worker inventory. `./ptm metrics` prints the private Prometheus endpoint. See the [monitoring guide](operations.md).
- `./ptm status` shows session details without the owner, invitation or OBS credentials. Player notes are visible to the creator.
- `./ptm stop` or Ctrl-C shuts down the studio. Normal teardown removes the session's worker resources. The worker itself remains running.
- `./ptm clean` recovers abandoned worker leases, stale studio keys and incomplete saves in this checkout. It skips active leases. A mismatched network serial stops cleanup. Check the worker inventory and the log if a worker call fails.
- Every retained run includes two complete archive files and private metadata under `$PTM_STATE_DIR/library/` (default `.local/library/`).
- **Returned runs** holds six live reports. To free a place, use the trash button next to a run and confirm **Remove run**, or [save and clear the whole batch](replay.md#saving-playtest-results). Removing an unsaved return permanently loses that playable copy. Use **Keep run** first if you need it later. Removing a live return leaves saved files alone. A player with the send dialog open can keep writing while the inbox is full. Sending becomes available automatically as soon as a place opens.
- Keep archives on a trusted host. They contain RAM, game files and the report note. Match the original host kernel, GPU, runtime and driver. An incompatible restore fails closed. Never post an archive, disclose a studio key or commit the `.local` directory.
- A failed monitor read makes that copy unavailable for further inputs or captures. Restore the source, retry a seat or reopen the returned run. If GPU capture is unavailable, restart from a shorter session. The renderer uses a bounded journal.
- If a player leaves and a replacement cannot start, that seat is marked **Unavailable**. Check the worker log and available resources, then use the circular arrow beside the seat to restore it. The queue waits for a verified copy. Other players and returned runs stay available.
