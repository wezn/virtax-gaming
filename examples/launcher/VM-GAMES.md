# Play in a Virtax VM

If your private library already has the **VM games** tab, open it and choose **Keep ready** on either game. Once it says **Ready until**, follow the [two-minute tour](#a-two-minute-tour).

**Start VM** boots a game on demand. **Keep ready** reserves a copy until the
time on the card. A host shortcut for the same game may also appear in the
library. Check **Host desktop** or **VM** on the card before starting.
If you see **Needs setup**, select the card for a repair step. Opening the
library runs no hardware tests. Use `./ptm vm-games --check` on an idle host
for a fuller check, including video encoding.

During startup, **Keep loading in library** returns to the card. Once it
says **Ready until**, choose **Play**. If an unused reservation expires,
**Start VM** in the message requests a new VM, even for a game with a host
shortcut. A failed startup offers **Dismiss VM error** after you check setup.
Neither a refresh nor dismissing the message starts a game.

On **Home**, **Resume** returns to the most recent paused game. Other paused
games appear beside **Also paused**. A pause keeps the game in its VM. It
won't survive ending the VM or restarting the host. Invited players can
also [save a Slipstream flight](ACCOUNTS.md#save-a-slipstream-flight) if the
host enables it. See [what survives a disconnect, a service exit or a
fresh worker](RECOVERY.md) for the recovery matrix and measurements.

## Run a separate demo

On a [prepared GPU host](#prepare-a-host), run these commands from the Virtax Gaming checkout.

```bash
./ptm vm-games --check
./ptm vm-games
```

Open the **private link** in the file named by the second command. Keep the whole link private, including the part after `#`. The server listens on loopback port 7929. For a remote host, forward that port over SSH and open the link in a recent browser with WebCodecs on your computer. Keep the terminal open during play.

The command preloads two games in parallel. It uses a temporary library with its own key, favorites and VMs. **Ctrl+C ends both sessions and discards their progress.** The personal library, desktop games and saved logins stay separate.

- Use `./ptm vm-games --game slipstream` for just the Linux game or `--game range` for the Windows game.
- Add `--no-preload` to start machines on Play, or `--port 7930` to use another local port.
- Run `.venv/bin/python -m tools.launcher.vm_check --prepare` before a demo to build the Windows disk and an optional clean Linux checkpoint. Add `--game range` or `--game slipstream` to prepare just one.

## A two-minute tour

1. Open **Vector Range** once the card says **Ready until**. Click the orange target. Each hit lights a segment across the top.
2. Click the frame rate in the toolbar. Under **About this VM**, check the graphics path, shader hits, startup time, guest CPU and memory. **Test response** measures ten input changes in the actual video. Turn on **Show live stats while playing** to keep the small readout in fullscreen.
3. Open the player gear and select **120 fps** on a fast connection. The virtual monitor stays at 1080p. Try **Test response** again.
4. Choose **Switch → Slipstream**. Start the flight, steer through a ring and hold Space to boost. Switch back to Vector Range. Your score is still there. Both games keep their own VM and only the one on screen receives input.
5. Use **Library** to pause. Refresh the page and resume either game. With the same private library open on a second device, choose **Move here** and confirm. The previous screen goes back to the library. A stale confirmation cannot take over a newer connection.
6. Choose **End session** when finished. This deletes that machine, including guest writes and unsaved progress. For a preloaded game, clear **Keep a fresh VM ready for 30 minutes** to release its resources immediately.

| Game | Keyboard and mouse | Standard controller | Touch |
| --- | --- | --- | --- |
| Vector Range | Move to aim, click to fire, R to reset | Right stick, right trigger or bottom button, top button to reset | Drag to aim, tap or use Fire |
| Slipstream | R to start, WASD or arrows to steer, Space to boost | Start, left stick or D-pad, right trigger or bottom button | Start flight, drag the stick, hold Boost |

Use the D-pad or left stick to highlight a card and the bottom button to play.
On **Home**, the bottom button resumes a focused paused game. The bumpers
change library tabs. The left face button toggles a card's favorite and the
top one opens settings. **Move here** starts with **Cancel** selected. Move
across to confirm. Release the controls between selections.

In either built-in game, the left bumper opens **Switch** when another game
is ready. The right face button cancels the switch. Back or View returns to
the library. With a keyboard use **Ctrl+Shift+L**, then **Enter**. On touch,
tap the handle at the top in fullscreen, then the back arrow.

Open the controller icon for the controls guide. Press Esc to release the mouse. In fullscreen, move to the top edge for the toolbar. A hidden tab pauses the VM and tries to resume it when visible. Closing a tab also leaves a played VM paused. Screenshots for the switcher stay in that tab and cover only the two built-in games.

## What stays warm

**Keep ready** loads the title, pauses it before player input and primes a compatible video encoder. This moves work before Play and reserves memory and GPU resources. An unused copy closes after 30 minutes. **Release VM** cancels it sooner. Play without preloading starts a one-off machine. You can leave the startup screen while the game finishes loading.

A **paused game** keeps its current state in memory. The spare encoder is released after a minute. The 30-minute timer applies to unused machines. A played VM stays until you end it, its service stops or the host reboots. A host reboot loses VM progress. A private library restart can reconnect to its independent VM services. The temporary demo instead ties the machines to its own process.

- **Vector Range** is a 1080p x64 Direct3D 11 program in an ARM64 Linux VM. It uses Wine, DXVK and Mesa Venus. The optional [Range runtime](../../tools/windows/RANGE.md) uses ARM64 Wine with FEX and ARM64X DXVK. The standard runtime uses Box64. An offline builder initializes Wine, checks the GPU and compiles both startup shaders. Later launches boot a new VM with a private copy-on-write disk over the clean, stopped builder image. The game checks both DXVK cache hits. A player disk never becomes the next template. Vulkan device state is initialized on every boot.
- **Slipstream** is a 1080p Linux OpenGL game using VirGL. The worker hands over each monitor picture in NV12, the encoder's own format. A fresh worker compiles its shader and draws the first view. For repeat play it takes a graphics checkpoint before any input. After End it creates a new VM from that checkpoint and verifies the opening frame.

The optional Slipstream preparation step also saves this clean start locally in `.build/slipstream/clean-start`. It uses about 0.8 GiB of disk space on the test host. A separate builder with no viewer creates it. The next worker gets private files and a new offline network. The launcher checks the game, host, driver, worker and file versions, then verifies the restored screen byte for byte against the opening frame's digest. A missing or incompatible checkpoint falls back to a fresh boot. Run `--prepare` again after a host reboot or build change. Played sessions never update this cache.

A restored flight already has a private boot disk and RAM. Once the opening
frame matches, the worker releases its temporary checkpoint copy. It skips
the extra base OS image used for a fresh boot. With **Keep ready**, ending
a restored game retires that worker and checks the clean start again
before preparing the next flight. This can add time between **End** and
**Ready**. A paused flight keeps its worker and resumes in place. A
missing checkpoint still falls back to a fresh boot.

With the optional checkpoint VMM, a worker stages a 512-byte ticket
instead of another copy of the sealed boot image. The VMM opens the
matching image read-only and gives each VM its own private mapping.
Pausing preserves its writes. Stopping the machine discards them.
RAM, graphics state, controls and the rest of the catalog stay private.
The launcher checks the restored screen as usual. If this path fails,
it retries with a full private disk in a new worker. Fresh boots and
shared shader generations keep their ordinary disks.

The host encodes AV1 or H.264. The browser chooses 10-bit AV1 if it can decode it, then 8-bit AV1, then H.264. Ten bits reduce visible steps in smooth gradients. A compatible decoder can run either title at up to 120 fps. Other H.264 decoders use up to 60 fps. Slipstream sends H.264 above 60 fps at 720p, because software decoders cannot keep up with its motion at 1080p. See the [picture quality measurements](MEASUREMENTS.md#picture-quality). If the link falls behind, the stream can lower bitrate and picture size while keeping motion smooth. It measures delivery of real video frames before trying a higher setting. **Restore my settings** retries your preferred setting immediately. These changes leave the guest display and control coordinates alone.

## Add VM games to a personal library

Follow the [private library setup](README.md#host-setup). Merge these two booleans into the top level of your existing `~/.config/virtax-gaming/library.json`. The complete example below also works for a new VM-only library.

```json
{
  "apps": [],
  "virtax_range": true,
  "virtax_slipstream": true
}
```

Restart the launcher when idle. Open **VM games** or add `?view=vm` before the link's `#`. If you have an existing host shortcut for Range, the VM tab starts the virtual version. Home still offers host play when there is no preloaded or active Range VM. Other desktop shortcuts keep their existing behavior. Use the [private HTTPS setup](README.md#optional-private-https-with-tailscale) for your own devices.

### Share shader discoveries

A game compiles some shaders only when their effect first appears, which can freeze that frame. Each built-in game has two such effects, an aurora and a storm in Slipstream, and two moving backgrounds in Vector Range. With this option one player's discovery prepares the effect for everyone who starts later. It is off by default. Add one key to the top level of `library.json`.

| `virtax_shared_shaders` | What it does |
| --- | --- |
| `"off"` | The ordinary game, without these effects. |
| `"use"` | Start from the newest shared start. Never record anything about your game. |
| `"contribute"` | Also record which of the game's two known effects you had to compile. |

Invited players on the [account server](ACCOUNTS.md) can use shared starts, but `"contribute"` never applies to them. It is the host owner's choice, not theirs.

The guest can only name effects this host already knows. The launcher stores each one as an empty file, so 48 reports of the same effect are still one file. It takes no file, cache, picture, input or snapshot from a player's VM.

Nothing is built while people play. When the host is idle, run the builder yourself or from your own scheduler. Use `range_shared` in place of `flight_shared` for Vector Range. Both take the same options.

```sh
.venv/bin/python -m tools.launcher.flight_shared --build
.venv/bin/python -m tools.launcher.flight_shared --status
```

#### Slipstream starts from a VM snapshot

The builder boots its own offline VM from the host's game files, draws each reported effect and saves a VM snapshot at the opening frame. It never opens a control connection to the VM it saves. Two test forks on separate networks must then show the same opening frame and the same pictures without compiling anything. Only then does one atomic rename offer the new start to the next player. The first build works before any discovery and gives players the fast start.

Each player gets private copies of the snapshot's memory and disk, a new network and zero progress. A session keeps the generation it started with, even if a newer one appears. If a snapshot does not restore, the launcher stops offering it and boots the game normally.

- **Roll back** with `--rollback`. It returns to the previous generation and remembers not to rebuild the rejected set. Run it again to return to an ordinary start.
- **Remove everything** with `--clear`. Running games are unaffected.
- **Limits**: about 0.85 GB of disk per generation. The current and previous ones are kept, plus any that a running game still uses, up to four. A build needs 8 GiB of free disk and 8 GiB of available memory, stops after four minutes and tries a failing set twice.
- **Updates**: a new game build, driver, GPU, GPU firmware, kernel, worker or display size makes every older generation unusable. A new game build also forgets the discoveries.

[Measured on the GB10](MEASUREMENTS.md#shared-shader-starts), shared starts removed two freezes of about 0.27 s per flight without a slower start.

A snapshot saves the guest's memory and its list of graphics commands. The host replays that list for every fork, so the NVIDIA driver compiles the prepared shaders before the opening frame instead of during play. A shared start brings the small driver cache its clean builder filled, which makes this quicker. Each session gets a private copy. What its game adds is deleted with the VM. Forks of one snapshot also start with the same kernel memory layout. Treat them as sessions of the same trusted game, not as separate security domains for hostile programs.

#### Vector Range boots a clean disk

Venus cannot save a running Vulkan guest, so Vector Range never forks a VM. Its builder draws the reported effects, stops, and keeps only its disk. Every player boots a new VM with a private copy-on-write disk over that image. Two test boots on separate networks must first draw the same pictures as a cold machine without compiling during play.

The disk holds the game's own DXBC files and DXVK's intermediate shaders. It holds no Vulkan pipelines and no driver cache. Each boot creates its pipelines again, in its own Vulkan context, before the opening picture. This adds about 0.6 s to the start and [removes the freezes](MEASUREMENTS.md#vector-range-clean-disks).

The ordinary disk serves players until the first discovery. A generation uses about 1.2 GB and takes about 36 s to build and check. Its key also covers the Vulkan driver, device and pipeline cache UUIDs. If a shared disk does not start, the same launch continues from the ordinary one. Rebuild the [Range runtime](../../tools/windows/RANGE.md) before using the option, because older packages do not have these effects.

### An offline Windows game

For a trusted portable x64 game you have permission to run, add a top-level `virtax_windows` array to the personal library. Start with a small offline program that runs without installation or sign-in.

```json
{
  "apps": [],
  "virtax_windows": [
    {
      "id": "glider",
      "name": "Glider",
      "exe": "/opt/my-games/glider/Glider.exe",
      "include": ["Data", "settings.ini"],
      "shader_cache": false
    }
  ]
}
```

Use a unique ID of up to 24 lowercase letters, digits, hyphens or underscores, starting with a letter or digit. The host copies the executable and only the named adjacent files and folders. Keep source files stable during preparation. Hidden files, links, duplicates and mounted filesystems inside the tree are rejected. Keep credentials, personal saves and launchers out of these folders. Sessions have no guest internet and no persistent save directory. Compatibility depends on the program. The [compatibility matrix](../../tools/windows/COMPATIBILITY.md) lists the graphics APIs that work and how to test them.

The first launch copies the files into a verified, read-only game volume under `.build/venus-gamecast/portable-games`. Later launches reuse it while the source files' sizes and timestamps are unchanged. Every VM of the game shares its pages in host memory. A VM's own changes to game files stay in host memory, are limited to about 1 GiB and are lost when the VM ends.

| Limit | Game volume | Without volume support |
| --- | --- | --- |
| Selected files | 48 GiB | 512 MiB |
| Entries | 200,000 | 8,192 |
| Free host disk for the first launch | Twice the game's size plus 20 GiB | The game's size |

Unused volumes beyond 96 GiB in total are removed, oldest first, before another one is built. You can delete the `portable-games` folder while no VM games are open. Game volumes need `e2fsprogs` on the host and a private VMM with `--gamecast-data`. Otherwise each VM receives its own copy within the smaller limits.

**Lock mouse** follows the game's cursor, so menus and inventories free the pointer. If a game draws its own cursor and clicks land in the wrong place, choose **Unlocked mouse → Menu cursor** in the player gear.

Set `shader_cache` to `true` only if it is safe to launch the game unattended. On a cache miss a separate offline builder briefly starts it and attempts a clean exit. A recognized DXVK shader pair of up to 32 MiB can be reused on matching game and runtime versions. Other guest files are discarded. **About this VM** reports observed startup hits. Cache hits alone do not establish a speedup.

### Minecraft and Overwatch

Some games need their own runtime, an account and somewhere to keep progress. Each of these titles gets a disposable GPU VM like the other games. Add a top-level `virtax_titles` array to the personal library and restart it. Every path is absolute and points to files you already installed on this host.

```json
{
  "virtax_titles": [
    {
      "id": "minecraft",
      "type": "minecraft",
      "name": "Minecraft",
      "instance": "26.4.1",
      "internet_via": "/home/me/infrastructure/virtax/slirp",
      "paths": {
        "launcher": "/home/me/PrismLauncher",
        "prism": "/opt/prism",
        "java": "/home/me/PrismLauncher/java/java-runtime-epsilon",
        "desktop": "/opt/desktop"
      }
    },
    {
      "id": "overwatch",
      "type": "overwatch",
      "name": "Overwatch",
      "internet_via": "/home/me/infrastructure/virtax/slirp",
      "paths": {
        "game": "/opt/overwatch/Overwatch",
        "fex": "/opt/fex/usr",
        "fexbin": "/opt/fex/stable",
        "rootfs": "/opt/fex/rootfs",
        "wine": "/opt/wine-11.0-staging-amd64-wow64",
        "dxvk": "/opt/dxvk-3.2.1/x64"
      }
    }
  ]
}
```

| | Minecraft: Java Edition | Overwatch |
| --- | --- | --- |
| Runs on | ARM64 Java, Vulkan | FEX, Wine, DXVK |
| VM | 6 CPUs, 8 GiB | 8 CPUs, 16 GiB |
| `paths` | Prism Launcher's data folder, its portable build, a Java runtime and a folder with `usr/bin/openbox` | The game's folder, FEX and its thunks, the FEX executables, an x86 root filesystem, Wine and DXVK's x64 DLLs |
| Sign in | Once, with a Microsoft device code | In the game |
| Kept after **End session** | Worlds, screenshots, options, servers and the sign-in | Settings and DXVK's pipeline cache |

**Files.** The first launch packs these folders into one read-only disk under `.build/venus-gamecast/titles`, which takes about as much space as the game. It rebuilds the disk when a file's size or time changes, for example after a game update. Run `.venv/bin/python -m tools.launcher.titles` to do this beforehand. A Minecraft disk never includes the host's accounts, worlds or launcher settings. Mods, their configuration, resource packs and shader packs in the instance are included.

**Internet.** A title is offline unless `internet_via` names the worker's [outbound network helper](https://github.com/wezn/virtax-arm64/blob/main/worker/local/README.md#optional-outbound-internet). Its VM then reaches public IPv4 addresses, but not the host or its local network.

**Saves.** When a session ends, the VM closes the game and packs the files in the table. The host keeps that archive and the one before it in `~/.local/state/virtax-gaming/titles`, readable only by you. It never opens them. They can contain a game sign-in, so treat them like a password. To start again, delete the title's folder while the game is closed. Nothing is packed while a game is only paused, so a host restart loses progress since the last **End session**.

Only the host's owner can open these titles. Invited players never see them. Pausing stops the whole VM, so an online match or server will disconnect you.

Overwatch's disk is larger than 64 GiB and needs a VMM built from a worker checkout which accepts disks of that size. The publisher decides whether a game may run in a VM and which accounts it accepts. Check its terms before signing in.

## Prepare a host

The tested development machine runs Ubuntu 24.04 ARM64 on an NVIDIA GB10 with KVM, a working GPU worker, a cached Ubuntu image, a user systemd manager and FFmpeg with NVIDIA AV1 and H.264 encoders. Use the [GPU setup](../../docs/setup.md#2-prepare-the-real-worker) and the [Windows runtime prerequisites](../../tools/windows/README.md#vector-range-inside-a-virtax-vulkan-vm). The Windows build expects local Wine, Box64, DXVK, MinGW and audio files and the Venus lab in the worker checkout. Its first run downloads vkd3d-proton for Direct3D 12 and builds Mesa's OpenGL driver from the lab's source. The Linux-only demo can skip the Windows build.

Use the matching sibling Virtax GPU checkout with the Gamecast VMM and monitor changes. These commands stage the private helper binaries for this application. They leave installed worker binaries and existing checkpoints alone.

```bash
export VIRTAX_SRC="$(realpath ../virtax-gpu)"
./ptm setup
make -C examples/slipstream gamecast VIRTAX="$VIRTAX_SRC"
(
  cd "$VIRTAX_SRC"
  VIRTAX_NO_HOST_MODULE=1 cargo build --locked --release -p virtax-vmm
)
bash tools/windows/venus-build.sh
bash tools/windows/venus-build.sh --gamecast-vmm "$VIRTAX_SRC/target/release/virtax-vmm"
.venv/bin/python -m tools.launcher.vm_check --probe --prepare
```

To enable the optional private boot mapping for prepared Slipstream
games, stage the matching release VMM in this checkout while idle.

```bash
make -C examples/slipstream checkpoint-vmm VIRTAX="$VIRTAX_SRC"
```

This installs only `.build/slipstream-checkpoint/virtax-vmm` here. It does not replace the
worker in the user's profile or require a new checkpoint. Move this file
aside after games drain to return to full private copies. Never modify a
clean boot image in place.

Check the output for **clean checkpoint ready**, **template ready** and **copy-on-write**. Without support for the private boot device, the runtime uses full disk copies. Updating the runtime, driver or VMM can require rebuilding the template. Run checks while idle. Close the standalone Venus lab before starting the library VM.

For the faster built-in Range startup, follow [Build the dedicated Range runtime](../../tools/windows/RANGE.md) after these steps. It uses a separate clean disk. Portable titles and the standalone lab continue to use the standard runtime.

## Verify on a prepared machine

End personal sessions and release unused machines first. Install Playwright Chromium in the project environment. Each command uses disposable guests or its own temporary catalog.

```bash
.venv/bin/python -m tools.launcher.vm_disk_test
.venv/bin/python -m tools.launcher.vm_test
.venv/bin/python -m tools.launcher.vm_switch_test --both
.venv/bin/python -m tools.launcher.vm_controls_test
.venv/bin/python -m tools.launcher.vm_idle_test
.venv/bin/python -m tools.launcher.vm_network_test --recover --roam
.venv/bin/python -m tools.launcher.vm_portable_test
.venv/bin/python -m tools.launcher.vm_volume_test
.venv/bin/python -m tools.launcher.vm_bench --game range --fps 120 --runs 3 --resume --out timings.json
```

The volume test generates a 3 GiB game, plays it in two VMs at once and checks every file, their isolation and the write limit. It needs about 30 GiB of free disk while it runs.

The idle test waits for the one-minute encoder timeout. Use `vm_idle_test --expiry` to also wait for the full 30-minute VM timeout. It verifies that a played game can still resume with its score.

### Replay synthetic input without a VM

Run `.venv/bin/python -m tools.launcher.input_trace --out .build/input.json` with
Playwright Chromium installed. The isolated page uses the launcher player,
synthetic DOM events, a standard gamepad double, a fake decoder and a recording
socket. The Python relay writes real guest packets to a simulated transport.
The report compares the ordered packets, displacement and shot positions
with the script, including a delayed compatibility mousemove, touch lift,
disconnect and a new session while the toolbar Escape key is down.
The replacement controller must return to neutral before it can take over.
The test compares diagonal travel over 16 ms with four 4 ms polls. The
player requests this shorter interval only during focused play with a
standard controller. Browser scheduling and device update rates can limit
the actual frequency. Menus still use animation frames.

Mouse rates of 125, 500 and 1,000 Hz, 60 and 120 fps presentation ticks and
0 or 40 ms one-way delay are simulated. Each tick drains the writer in order.
A missing sample can indicate later coalescing even when final aim is correct.
These checks cover delivery to the guest interface. They cannot measure a
physical device or prove that a sub-frame press was visible in a game.
For the guest queue and its reserved release slot, also run
`.venv/bin/python -m pytest tests/test_vm_opening.py` with the guest headers staged.

### Measure performance

See the [measurements on the development host](MEASUREMENTS.md) for results and limitations. The benchmark runs in local Chromium. Use `--game slipstream` for the flight game, `--h264` for a browser without AV1, or `--mbps 100 --delay 40` for a simulated 100 Mbps link with 40 ms of extra delay in **each** direction.

- **Play to picture** ends at the first video frame drawn to the game canvas. By default preparation runs before Play. Use `--once` to include VM startup with the host's existing caches.
- **Play to response** includes the first press of Space. The benchmark waits for the opening frame with the indicator off, sends the press and watches for the Range lamp or Slipstream boost on a new frame. It then verifies the release.
- **Input** measures a separate series of presses and releases during play. Use `--samples 72` for 36 of each per run. The report pools these timings across runs. Physical controller delay, display scanout and travel over a real network are outside this measurement.
- **Resume** measures the click to the first new frame after briefly returning to the library. The test checks that the same game session resumed.
- **Video changes** with `--switch` report the time from Apply to the new picture, the gap from the last old picture to the first new one, and the longest gap from Apply through at least 850 ms of the new stream. The old stream can continue while the new encoder starts.

`--out` writes a JSON file with per-run results, the individual input timings and a summary. The 95th percentile uses the nearest rank. Compare like settings and check the recorded codec, height, reconnects and automatic changes before interpreting the timings.

### Trace a control to its first visible frame

Use an idle, prepared host. Each command runs in local Playwright Chromium
with a temporary library and one new VM. Run the commands one at a time.

```bash
mkdir -p .build/measurements
for source in sweep mouse key pad stick touch drag; do
    .venv/bin/python -m tools.launcher.vm_input --source "$source" --samples 120 \
        --out ".build/measurements/$source.json"
done
```

The player requests balanced AV1 at 120 fps. The probe rejects a reconnect,
video mode change or unexpected number of relay packets. Use `--delay 40`
for a 100 Mbps loopback link with 40 ms extra delay each way. The eight
positions used in a sweep must remain distinguishable. An ambiguous cycle
fails the run.

| Source | Synthetic input | Marker on the decoded picture |
| --- | --- | --- |
| sweep | Continuous free aim in Range at Chromium's mouse dispatch cadence | White target center at one of eight known positions |
| mouse | Alternating 64-pixel steps in Range | Target center arriving at or leaving the sample point |
| key | Space down and up in Range | Score bar lamp |
| pad, stick | Simulated standard controller trigger or horizontal stick in Slipstream | Guest sequence and boost or right bit paired with the exact scanout |
| touch, drag | Chromium touch on Boost or the right side of the on-screen stick | Same guest sequence and control bits |

The sweep checks every transmitted displacement and the final response.
Intermediate positions without a matching picture count as `unseen`. A game
can consume two movements in one tick. These positions stay in the trace and
out of the latency distribution. Other sources wait for a response before the
next change. A controller sample starts at the change to the simulated device,
so its timing includes the wait for polling.

Each row uses milliseconds on the browser's performance clock. `event` is the
event timestamp, `received` the first DOM callback, `sent` the socket call and
`queuedBytes` the backlog immediately before sending. The library records
receipt, completion of forwarding to the VM service and return of the encoded
picture. Its monotonic clock is aligned using the shortest of 12 round trips
before and after sampling. The reported uncertainty includes half the round
trip, browser clock quantization and the observed change in offset.

The marker confirms guest consumption. The interval from forwarding to the
returning picture includes VM transport, waiting for a game tick, rendering,
capture and encoding. There is no separate guest clock reading. `packet`,
`decode`, `decoded` and `draw` mark browser receipt, decoder submission, the
start of drawing the decoded picture and completion of the canvas call.
The summary gives the median, nearest-rank p95 and p99 and p95 minus median
as jitter. Event to visible frame excludes the physical device and display
scanout. The benchmark keeps timing and marker values only.

### Measure sustained play

`vm_sustain` plays continuously in a private VM while the simulated link changes. It records every drawn frame, timed key presses, sound gaps and video changes. `--links rough` holds packets like busy Wi-Fi. `dip` and `cliff` reduce the speed to 12 and 2 Mbps for a few seconds at a time.

```bash
.venv/bin/python -m tools.launcher.vm_sustain --game range --links local rough dip cliff
.venv/bin/python -m tools.launcher.stream_replay --links local rough dip cliff
```

`stream_replay` sends recorded clips through the same service and player. It needs FFmpeg with NVENC to record them on first use but no VM or prepared game. Use it to compare changes to the player and sender, then confirm them in a VM. See the [results and limitations](MEASUREMENTS.md#sustained-play-over-a-changing-link).

### Measure independent VM players

Run `.venv/bin/python -m tools.launcher.vm_capacity --players 2` for an
offline scoring simulation. The [capacity guide](CAPACITY.md) describes
the fixed workloads, exclusive hardware trial, safety limits and how to
compare the slowest viewer across multiple private VMs.

### Measure GPU contention

Use an idle single-GPU test host. This optional test deliberately keeps a second CUDA context busy. It needs NVCC, `nvidia-smi` and a prepared Range VM image. Select the correct CUDA architecture for the device. These commands use a GB10.

```bash
mkdir -p .build/measurements
nvcc -O3 -arch=sm_121 tools/windows/gpu_load.cu -o .build/measurements/gpu_load
.venv/bin/python -m tools.launcher.vm_contention_test \
  --binary .build/measurements/gpu_load --samples 88 --out .build/measurements/forward.json
.venv/bin/python -m tools.launcher.vm_contention_test \
  --binary .build/measurements/gpu_load --samples 88 --reverse --out .build/measurements/reverse.json
```

Each workload gets a new game and a new browser page. The job begins after the game is ready, runs throughout the player test and stops on exit or after 90 seconds. Compare kernels per second only for the same iteration count and batch size. Check the competing job's throughput alongside the game's input delay, frame rate, codec and resolution. A lower delay caused by starving the second job would be a poor trade.
