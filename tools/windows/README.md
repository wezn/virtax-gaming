# Windows graphics check on ARM64

This small Windows x64 program requests Direct3D feature level 11.0, creates a window and swap chain, clears the back buffer to red, green and blue, and verifies every pixel in staging memory before each presentation. It exits with a nonzero status on failure. The test does not need a game, an account or a network connection.

Build with Clang, LLD and the MinGW-w64 x64 headers and import libraries. From the repository root on Ubuntu 24.04, adjust `M` if using locally extracted packages.

```sh
M=/usr/x86_64-w64-mingw32
mkdir -p .build/d3d11
clang --target=x86_64-w64-windows-gnu -O2 -isystem "$M/include" -c tools/windows/d3d11.c -o .build/d3d11/check.obj
lld-link-18 /entry:start /subsystem:console /nodefaultlib .build/d3d11/check.obj \
  "$M/lib/libkernel32.a" "$M/lib/libuser32.a" "$M/lib/libd3d11.a" "$M/lib/libdxguid.a" \
  /out:.build/d3d11/check.exe
```

Use a private Wine prefix and a display with working Vulkan presentation. Point `WINE` to an x86-64 Wine binary, `BOX64` to the Box64 source tree, and `DXVK` to the unpacked DXVK release. Run this from a new test directory to keep DLLs separate from any game installation.

```sh
cd .build/d3d11
cp "$DXVK/x64/d3d11.dll" "$DXVK/x64/dxgi.dll" .
export BOX64_LD_LIBRARY_PATH="$BOX64/x64lib"
WINEDLLOVERRIDES='dxgi,d3d11=n' box64 "$WINE" check.exe
```

Check the DXVK logs for the selected device as well as the successful exit. The tested GB10 host used Ubuntu ARM64, Box64 v0.4.4, Wine 11.0 x86-64 WoW64, DXVK 3.2.1 and NVIDIA 580.173.02. All three 640 × 360 readbacks matched. This checks the host graphics path only. For a Vulkan-capable guest, use the separate Venus lab below. Passing this check does not establish compatibility with a specific game or its online services.

## Overwatch gameplay on the GB10

We played Overwatch in the Practice Range through a browser connected to [Gamecast’s 1440p desktop](#prepare-a-separate-1440p-desktop). The game ran on the ARM64 GB10 host. The [26-second recording](../../docs/evidence/windows/overwatch.mp4) shows Brigitte hitting training bots with her flail, raising her shield and moving into the firing range.

The Gamecast overlay shows the live stream resolution (2560 × 1440), codec (AV1) and browser draws per second. The desktop also delivered stereo audio. The screen recording is silent. We cropped out the private link and player name and scaled the video to 1190 × 540 for the README.

This test covered the Practice Range. Online matches and running Overwatch in a Virtax VM remain unverified. The separate [Battle.net guest test](#battlenet-in-the-guest) reached the sign-in form.

### Overwatch launcher trial

On the GB10, the official Battle.net installer ran in a dedicated Wine 11.0 WoW64 prefix on an isolated X display. The embedded browser repeatedly exited before login under stock Wine. A separate copy of the prefix with Wine **11.0 Staging**, Box64 v0.4.4 and browser hardware acceleration off reached the Battle.net login form. The launcher language was English (UK). The Windows test above also passed with DXVK 3.2.1 in that Staging prefix.

The installed game exited in its loader with Box64. We launched the x64 game client separately through FEX with the same Wine Staging prefix and DXVK 3.2.1. Battle.net stayed on Box64, so its Play button still uses the original path. The game needs write access to its data archives.

The host test used a local FEX 2612.1 build with a partial instruction fetch fix related to [FEX issue 6141](https://github.com/FEX-Emu/FEX/issues/6141) and the FEX disk cache disabled. Shader compilation caused long pauses during startup. No Blizzard software, Wine prefix, credentials or remote display links are included here.

## Vector Range streaming lab

This standalone experiment runs a D3D11 target range through Box64, Wine and DXVK on the ARM64 host. It uses its own Xvfb display (`:94`), Wine prefix, PulseAudio server and loopback port. It does not connect to a running game, the login desktop or a Virtax guest. It shares host memory and the GPU.

The launcher targets our Ubuntu 24.04 GB10 development host. It expects the local Box64, Wine Staging 11, DXVK 3.2.1 and MinGW/LLD trees referenced in [range.sh](range.sh) under `.build/overwatch`. It also needs Xvfb, Xauth, xdpyinfo, XTest, Clang, FFmpeg with av1_nvenc, the project venv and Playwright Chromium. To prepare the private audio binaries once, from the repository root run

```bash
mkdir -p -m 700 .build/stream-lab/pkg
(
  cd .build/stream-lab/pkg
  apt download pulseaudio pulseaudio-utils libspeexdsp1 libwebrtc-audio-processing1
  for pkg in *.deb; do dpkg-deb -x "$pkg" ../sys; done
)
```

Start a temporary unit from the repository root. Use 60 or 120 for the frame rate. Keep the unit boundary so the display, audio server and Wine processes exit together.

```bash
systemd-run --user --unit=ptm-range --collect --working-directory="$PWD" \
  --property=RuntimeMaxSec=15min --property=Nice=5 \
  /bin/bash "$PWD/tools/windows/range.sh" --fps 60
```

Once ready, the launcher writes a private URL to `.build/stream-lab/link`. Keep it private. Use a localhost tunnel for port 7920 on a remote client. Click to capture the pointer, shoot with the left button, reset with R and release with Escape. Only one player can connect. Reload after a playback stall. For an automated run with no player connected, use

```bash
.venv/bin/python -m tools.gamecast_test
systemctl --user stop ptm-range
```

While aim is locked, the player forwards raw pointer updates when available and ignores the corresponding frame-aligned mouse events. Browsers without raw updates use ordinary mouse movement. Press Escape to return to absolute menu coordinates.

The test checks for a stereo hit, positive mouse movement, duplicate input and 24 Space transitions. Timings start at a Chromium key event and end at the first canvas draw with the matching marker. FPS counts decoded draws. This excludes physical input, display scanout and the remote player's network. The range is a lightweight shader workload. These measurements cannot predict Overwatch frame rates.

The relay defaults to 1920×1080 BGR0 through X11 and an 18 Mbps NVENC video target. It sends AV1 plus 48 kHz stereo PCM over one WebSocket. PCM adds about 1.54 Mbps. Slow clients can stall the stream. The relay disconnects when too many frames await acknowledgement. Check the unit journal if NVENC cannot allocate a CUDA context.

### Prepare a separate 1440p desktop

To leave an existing game on another X display running, start an empty desktop
on the lab display. It needs ImageMagick `display` and the DejaVu fonts.
It shares `:94` with the range and standalone app, so run only one of those
three labs at a time. A running attached player on another display can stay open.

```bash
systemd-run --user --unit=ptm-qhd --collect --working-directory="$PWD" \
  --property=RuntimeMaxSec=15min --property=UMask=0077 \
  /bin/bash "$PWD/tools/windows/range.sh" --qhd --desktop --port 7928 --fps 60
```

Open the private URL in `.build/gamecast-desktop/link` over localhost.
**Desktop ready** and alternating one-pixel lines identify the new display.
The player sizes the canvas from the decoded video. The 2560×1440 stream uses
four AV1 tiles, a 32 Mbps video target and a private stereo sink. The browser
may scale the picture to fit the window.

This starts no Wine processes and moves no windows. For a later switch, let
the download finish and quit the old launcher cleanly. Wait for the old Wine
server to release the prefix before relaunching with that same prefix on the
prepared display. Keep the old viewer open until the new one works. A launcher
may ask for sign-in again. Closing a player tab only disconnects that viewer.

To test rendering on an **offline range** separately, run the two commands
below after the desktop unit has ended. The test sends keys and clicks, so
use only the range link. It checks both decoded video and canvas dimensions,
then measures fresh frames, colors, input and audio.

```bash
systemd-run --user --unit=ptm-qhd-range --collect --working-directory="$PWD" \
  --property=RuntimeMaxSec=15min --property=UMask=0077 \
  /bin/bash "$PWD/tools/windows/range.sh" --qhd --frame-ids --fps 60
# Once .build/stream-lab/link is ready
.venv/bin/python -m tools.gamecast_test --expect-size 2560x1440 --frame-ids --rounds 30
```

## Windows applications in Gamecast

The same player can launch a trusted local Windows executable on this development host. Run the range first to verify dependencies. Supply an absolute executable path and a separate copy of any writable game files. Wine runs with your user permissions. Only launch trusted software. The app can write to its own installation directory.

```bash
systemd-run --user --unit=ptm-gamecast-windows --collect --working-directory="$PWD" \
  --property=RuntimeMaxSec=3h --property=TimeoutStopSec=15s --property=Nice=5 \
  /bin/bash "$PWD/tools/windows/range.sh" --app /absolute/path/to/game.exe --port 7923 --fps 60
```

This uses a separate persistent prefix under `.build/gamecast-windows/prefix` and a private link at `.build/gamecast-windows/link`. The app and range reserve the same test display and run one at a time. Neither imports an existing login. The launcher selects native DXGI and D3D11 when both DLLs sit next to the executable. A launcher may exit after starting another process, so the desktop remains available until the unit stops. Check `.build/gamecast-windows/app.log` if the desktop stays empty. Stop only this unit with `systemctl --user stop ptm-gamecast-windows`.

Click inside the picture for absolute menu input and keyboard focus. Click the aim button for relative movement. Escape returns to menu mode. Wheel and left, middle and right buttons are supported. Key mapping uses physical US keyboard positions. The browser has no clipboard bridge.

The shared [Virtax flight player](../../examples/slipstream/README.md) uses a different backend. The Windows app still renders on the host. We tested this `--app` launcher with Vector Range. The [Overwatch session](#overwatch-gameplay-on-the-gb10) used a separate desktop and a manually launched FEX client.

### Attach Gamecast to a running game desktop

Use this when a launcher is already signed in or downloading a game on a private
host Xvfb. The player uses the same windows, Wine processes and files. It never
launches Wine, imports a profile, changes the display mode or moves the game
into a VM. The original desktop keeps its own expiry time.

Identify the PID of the game session's Xvfb from its launcher. The relay accepts
an owned, single-screen 1600×900, 1920×1080, 2560×1440 or 3840×2160 Xvfb with 24-bit depth, a private
Xauthority file, TCP disabled and `-noreset`. Set `xvfb_pid` to that PID, then
run this from the repository root.

```bash
systemd-run --user --unit=ptm-gamecast-attach --collect --working-directory="$PWD" \
  --property=UMask=0077 --property=NoNewPrivileges=yes \
  "$PWD/.venv/bin/python" -m tools.gamecast --attach-xvfb "${xvfb_pid:?set the game Xvfb PID}" \
  --port 7927 --fps 60
```

Open the private URL in `.build/gamecast-attached/link` in an AV1-capable
browser. For remote play, forward port 7927 over a private localhost tunnel.
Anyone with the link and tunnel can control the signed-in desktop. Keep the old
viewer open until the same launcher appears. Click in the picture for keyboard
focus and menus. Use **Lock aim** for relative mouse movement and **Esc** to
release it. This mode sends video and input only. It never opens the host audio
device.

Capture starts after authentication. Closing the tab stops capture and releases
held controls. Reload the private link to reconnect. To remove just the player,
run `systemctl --user stop ptm-gamecast-attach`. The relay also exits when the
original Xvfb process ends, even if another desktop reuses the display number.

## Vector Range inside a Virtax Vulkan VM

For the private game library, follow [VM games](../../examples/launcher/VM-GAMES.md).
It uses the runtime below to prepare a clean offline disk, then boots a
private copy and pauses the loaded game until Play. The commands in this
section exercise the standalone lab.

The built-in library game also supports a [dedicated ARM64 Wine runtime](RANGE.md)
with a separate disk and a faster startup path. This option leaves the
standalone lab and the portable Windows game runtime in place.

This opt-in lab runs the x64 D3D11 check and Vector Range in a disposable
ARM64 Ubuntu VM. The guest uses Box64, Wine Staging, DXVK, a Mesa Venus ICD,
Xvfb and a private PulseAudio sink. The host sees the guest as a virtio GPU
client and encodes the returned frames with NVIDIA AV1. The test has no guest
internet access and uses a fresh Wine prefix on each boot. It does not read
a game installation, a running display or a host prefix.

The tested machine is a GB10 running Ubuntu 24.04 ARM64 with 4 KiB host pages.
Use only trusted local programs. Start with the Windows build tools and
private audio runtime from the host range instructions. You also need
`libyuv0`, `libxdamage1`, `libxcomposite1`, XTest, zstd, FFmpeg with AV1 NVENC tile support,
the project venv with Playwright Chromium, and a
sibling checkout of [Virtax with Venus](https://github.com/wezn/virtax-arm64)
including its experimental VMM, local GPU profile and guest test prerequisites.
First verify the worker on its own, then run the browser check.

```bash
(
  cd ../virtax-gpu
  VIRTAX_NO_HOST_MODULE=1 cargo build --locked -p virtax-vmm
  make -C worker/gpu/virgl test-venus-vm
)
bash tools/windows/venus-build.sh
.venv/bin/python -m tools.venus
.venv/bin/python -m tools.venus --fps 120 --rounds 72
```

The build script packages only the listed runtime binaries, the two test
programs and their libraries into an ignored local archive. The launcher
accepts `--virtax`, `--vmm` and `--home` to point at other trusted build and
profile paths. It starts a private worker with its own catalog and sockets.
Neither the installed worker nor its VMM binary is replaced. A failed
first Wine setup client can leave the server writing registry files. The
launcher waits for the server and requires a successful second Windows
client in that case. The guest kernel's `oom_kill` counter is checked before
launch. An out-of-memory kill during setup fails the test. Once the player
is running, the launcher warns on each increase and leaves the session open
as long as the relay is healthy. DXVK must select NVIDIA-backed Venus, and all 691,200
pixels in the three staging reads must match before the range starts.

For a larger check, run the following command. It uploads 18 different
4096 × 4096 RGBA8 images and keeps all 1152 MiB of textures live. It uses
one 64 MiB staging image, reads back in reverse order and compares all
301,989,888 pixels before starting the usual browser test. Allow additional
host GPU memory for this option.

```bash
.venv/bin/python -m tools.venus --check-textures --memory-mib 4096 --dxgi-memory-mib 4096
```

On the GB10, the guest's DXGI adapter description reported 93409 MiB each
for dedicated and shared memory. These refer to shared hardware and cannot
be added together. `--dxgi-memory-mib 4096` sets both DXVK adapter size
options and checks that the probe reports at most 4096 MiB for each. This
is a hint for applications that size their resources from the adapter
description. The separate DXGI local budget query still returned 93409 MiB.
This option cannot enforce a physical allocation limit. Standalone apps
need `--dxvk` to use it. The default leaves DXVK's memory settings unchanged.

For applications with many CPU-mapped GPU buffers, use `--hostmem-mib` to
select a Venus host-visible window of 1024 (default), 2048, 4096 or 8192 MiB
before boot. This controls the PCI address range and the combined size of
live Venus blobs. Guest RAM, DXGI reporting and device-local allocation
are separate. The launcher checks the window assigned by Linux. To test a
copy with 1152 MiB mapped at once, run the following from the Virtax checkout.

```bash
make -C worker/gpu/virgl test-venus-vm HOSTMEM_MIB=2048
```

The default test starts a single local browser at 1080p60, checks key transitions,
pointer lock, raw motion, a score change, reset and both audio channels, then
removes the VM and private link. Each run writes its measurements to
`.build/venus-gamecast/result.json`. The second command tests 1080p120 with
144 measured key transitions after warmup. To play manually use
`.venv/bin/python -m tools.venus --serve` and open the private URL in
`.build/venus-gamecast/link` on the same machine. Port 7926 is loopback-only.
Press Ctrl-C to remove the guest. While the lab is running with no player
connected, measure a longer session from a second terminal with

```bash
.venv/bin/python -m tools.gamecast_test --link .build/venus-gamecast/link \
  --rounds 60 --frame-ids --report .build/venus-gamecast/result.json
```

The guest waits for XDamage redraws, captures the root window with MIT-SHM
and converts BGRX to NV12. An idle screen refreshes after 100 ms. AV1 uses
four tiles and explicitly signals the limited-range BT.601 conversion.
One Virtax tunnel carries video directly into FFmpeg, with two capture credits
to bound queued frames. Another carries controls and returns stereo 48 kHz
PCM. On disconnect the guest releases any keys and buttons still held. The
browser uses the same Gamecast player and access checks as the host range.
Latency is measured from a browser key event to a matching canvas marker.
This excludes physical input, display scanout and a remote network.

The VM build of the range draws a counter and eight reference colors in the
top row. The browser reads them back from the decoded canvas. A repeated
counter means two canvas draws showed the same game frame. The game targets
120 draws per second, so the 60 Hz stream normally skips every other game
frame. The color check compares solid patch centers with the shader values.
It cannot measure texture quality or motion artifacts. Decode timing starts
at WebCodecs submission. Video bitrate excludes audio and transport overhead.

The [recorded GB10 runs](../../docs/evidence/windows/venus.json) used two
guest CPUs and 2 GiB RAM. At 1080p120, the browser displayed 119.49 distinct
frames per second over 15.525 seconds. The 144 key transitions took 32.45 ms
at the median and 38.6 ms at the 95th percentile. Reproduce each sample with
`--rounds 72` and either `--fps 60` or `--fps 120`. These are measurements of
this small shader workload on one machine.

Vulkan guest snapshots and forks are unavailable.

### Standalone Windows application inside a VM

After building the lab, supply a trusted executable that can run on its
own. This mode uploads one file and uses a fresh prefix. The defaults are
4 GiB RAM and an 8 GiB temporary disk. It does not search the executable's
directory for other files. The x64 D3D11 probe still has to pass before
the app launches.

```bash
.venv/bin/python -m tools.venus --serve --app '/path/to/standalone.exe' --dxvk
```

Use `--dxvk` for x64 D3D11 programs, including games started by a 32-bit
launcher. This places DXGI and D3D11 in the guest prefix's 64-bit System32
and leaves the 32-bit SysWOW64 files alone. A 32-bit command interpreter
launches the 64-bit graphics check from a separate directory before the
installer starts. It must still select NVIDIA-backed Venus and verify
every pixel. Omit the flag to leave the application's Wine DLLs unchanged.
The guest uses XComposite to retain the contents of covered windows, even
when no player is connected.

To exercise the standalone path without an installer, account or network,
extract only Vector Range from the local runtime archive. The uploaded
copy runs in a separate directory without the package's adjacent DXVK DLLs.

```bash
set -o pipefail
lab=.build/venus-gamecast
zstd -dc "$lab/runtime.tar.zst" | tar -xOf - game/aim.exe >"$lab/OfflineRange.exe"
.venv/bin/python -m tools.venus --serve --app "$lab/OfflineRange.exe" --dxvk \
  --hostmem-mib 2048 --memory-mib 4096 --dxgi-memory-mib 4096 --check-textures --fps 120
```

Once the private player is ready, wait five seconds for the range to open.
Run the following in another terminal with no player connected. It connects
twice to the same guest. Stop the first command with Ctrl-C after the check.

```bash
for run in initial reconnect; do
  .venv/bin/python -m tools.gamecast_test --link .build/venus-gamecast/link \
    --rounds 72 --frame-ids --report ".build/venus-gamecast/standalone-$run.json" || break
done
```

The [standalone run and reconnect](../../docs/evidence/windows/venus-standalone.json)
on the GB10 delivered 116.92 distinct frames per second over 32.476 seconds
of steady playback. The browser saw 59 skipped game frames and no repeats.
The 288 key transitions took 35.9 ms at the median and 45.3 ms at the 95th
percentile. First draws and the first key pair on each connection are recorded
separately. These local measurements cover Vector Range only.

To allow an installer to download files, explicitly select a trusted
Virtax slirp directory. It must contain
`slirp4netns` and `libslirp.so.0`. The example assumes the optional egress
helper is already prepared in the local profile.

```bash
.venv/bin/python -m tools.venus --serve --app '/path/to/installer.exe' --memory-mib 10240 \
  --internet-via "$HOME/infrastructure/virtax/slirp"
```

Use `--cpus` for 1 to 8 vCPUs, `--memory-mib` for 2048 to 16384 MiB of RAM
and `--disk-mib` for a 4096 to 65536 MiB temporary disk. The OS, runtime
and installed files share that space. The worker test checks for at least
4096 MiB of available host memory beyond the request before booting.
Allow additional room for other applications, the host driver and the
encoder. These options leave networking off by default.

This gives the VM outbound IPv4 through its own network namespace. The
launcher stages enabled public Mozilla roots from Ubuntu's
`ca-certificates` package. The player continues listening on loopback.
Only use trusted software. The experimental GPU proxy can load the host
driver. The guest has no access to the host's Wine profile through the
launcher. Windows apps and installers can start child processes, so the
player stays open until Ctrl-C. Closing the lab removes the installation
and all guest changes.

### Battle.net in the guest

With the official standalone installer already downloaded on the host,
the following configuration reached the empty sign-in form on the GB10.
Supply the path to your installer and the local slirp directory.

```bash
.venv/bin/python -m tools.venus --serve --app '/path/to/Battle.net-Setup.exe' \
  --dxvk --cpus 4 --memory-mib 10240 --disk-mib 65536 \
  --internet-via "$HOME/infrastructure/virtax/slirp"
```

In the earlier 4 GiB guest the kernel killed browser processes before
the form loaded. In the 10 GiB guest, the 32-bit launcher installed, its
sign-in form survived a reconnect and all 132,000 pixels in a covered
300 × 440 region returned after uncovering it. This test stopped before
sign-in. It does not establish Overwatch installation, game compatibility
or performance. A second login might affect an existing session. No host
Wine prefix, account data or game installation is needed for the test.
