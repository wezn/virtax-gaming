# Virtax Gaming for the desktop

An optional app and command line for playing a library's VM games outside the
browser. It lives entirely in this directory. The normal
[VM library](../../examples/launcher/VM-GAMES.md) runs in the browser as before.
The server, worker and release package need no extra dependencies.

**It is experimental. The browser stays the recommended player.** In
[tests on the server itself](MEASUREMENTS.md) this client responded a few
milliseconds sooner. No result from a separate computer and screen exists yet.

- **Players:** [install and use the app](INSTALL.md)
- **Library owners:** [turn on desktop pairing](../../examples/launcher/ACCOUNTS.md#pair-a-desktop-app)
- **Developers:** build and test it below

![The app's library with simulated games](images/library.webp)

## Platforms

| System | State | Evidence |
| --- | --- | --- |
| Ubuntu 24.04, ARM64 | Experimental package | The package check below in a fresh container. All tests. Separately, [play on a real VM](VM-TRIALS.md) with CUDA decoding and NVIDIA OpenGL on one machine |
| Ubuntu 24.04, x86-64 | Experimental package | The package check in a fresh container. All tests |
| Windows, x86-64 | Experimental package, unsigned | The package check on Windows Server 2025. Client tests, except those that start the library's server |
| macOS 15, Apple silicon | Experimental package, unsigned | The package check and client tests |
| macOS 15, Intel | Experimental package, unsigned | The package check and client tests |
| Other Linux systems | Build from source | Untested |
| Windows on ARM | Not built | |

The **package check** installs the package on a clean system, signs in through the
system's credential store, plays a simulated game with the keyboard, reopens it,
upgrades it and removes it. [CI](../../.github/workflows/desktop.yml) runs it for
every change to this folder. Those machines have no real graphics card, so it covers
software decoding, except that it used Apple's H.264 decoder on Apple silicon. No
Windows graphics decoder has run yet, and nobody has used these packages on a
personal Windows PC or Mac.

These remain untested everywhere: a physical display at 120 Hz, a real speaker,
a real controller in the app, VA-API, Wayland and screen readers (the app draws its
own pages and has no support for them).

On Ubuntu the package check uses the system service behind graphical installers. By hand,
with only a mouse and keyboard, App Center also installed and updated the package on
Ubuntu's minimal 24.04 ARM64 desktop in an emulated VM, password prompt included. App Center
can't remove a package that came from a file, so the app's menu entry has its own
**Remove Virtax Gaming**. Ubuntu asks for an administrator's password before it runs.

The window shows eight bits per color and standard dynamic range. HDR isn't supported.

## How sign-in works

The app uses the library's [device pairing](../../examples/launcher/PLAYER-INTERFACES.md).
It opens the player's own browser and shows a code to type there. It never reads a
browser profile, cookie or password, and never puts the code in an address.

Access tokens last ten minutes and stay in memory. The refresh token stays in memory
too, unless the player turns on **Stay signed in on this computer**. Then it goes to the
Secret Service keyring on Linux, Credential Manager on Windows or the login keychain
on a Mac, and nowhere else. A locked or missing store means a temporary session.
Each refresh token works once. The app removes the stored one before it sends it, so
a crash in between costs a new sign-in rather than a reused token.

## Build the packages

### Linux

With Docker, from the repository root, run

```sh
clients/native/packaging/build-deb.sh dist
clients/native/packaging/verify-deb.sh OLD.deb NEW.deb
```

The first command builds `dist/virtax-gaming-desktop_VERSION_ARCH.deb` in an Ubuntu
24.04 container, with Python packages checked against `uv.lock`. One commit gives the
same bytes each time while Ubuntu's compiler and libraries stay the same. The second
needs `uv sync --locked` and FFmpeg. It installs, uses, upgrades and removes the
packages in a fresh container. Set `VIRTAX_DESKTOP_VERSION=0.0.9` to build an older
version to upgrade from. Neither command publishes anything. The package isn't signed.

### Windows and macOS

Each package is built on its own system with Python 3.13, as the
[workflow](../../.github/workflows/desktop.yml) shows step by step.

```sh
clients/native/packaging/libraries.sh .build/prefix
PKG_CONFIG_PATH=$PWD/.build/prefix/lib/pkgconfig make -C clients/native
.venv/bin/python -m clients.native.packaging.bundle --prefix .build/prefix --out dist
```

The first command builds FFmpeg, dav1d, Opus and SDL from sources that are pinned by
their SHA-256. FFmpeg gets only the decoders that the app uses and no GPL parts. SDL
gets one [patch](packaging/patches/sdl2.patch). The last one adds a pinned Python and
writes a per-user installer and a zip, or a disk image. Downloads from CI are test
builds that expire after a week, not releases.

### Before a public release

| System | Needed | Until then |
| --- | --- | --- |
| Windows | An Authenticode certificate for the program, the installer and the uninstaller | SmartScreen warns about the download |
| macOS | An Apple Developer ID, the hardened runtime, and notarization of the disk image | Gatekeeper refuses the first start. Each update asks for a new sign-in, since the keychain can't tell that it is the same app |
| Ubuntu | A signed package repository | Updates are manual |

The hardened runtime needs every library signed by the same developer. `bundle.py`
signs each part without an identity today, so a release only has to change that
identity and the options. No certificate, key or release is part of this repository.

### From the checkout

To run the app from the checkout, build the library as described next and run
`.venv/bin/python -m clients.native.desktop`. `make -C clients/native screenshots`
draws the pictures in this guide again.

## Build on Linux

Use CPython 3.12 or 3.13, uv, a C11 compiler, pkg-config, SDL 2.0.18 or later,
libopus, FFmpeg with libdav1d and the H.264 decoder, and the corresponding
development headers. The software fixtures also need FFmpeg's libaom and
libx264 encoders. On Ubuntu 24.04 the packages are `build-essential pkg-config
libsdl2-dev libopus-dev libavcodec-dev libavutil-dev libswscale-dev ffmpeg`.

From the repository root, as a regular user, run

```sh
uv sync --locked
make -C clients/native
make -C clients/native test lint
.venv/bin/python -m clients.native.replay --frames 60
```

The Python entry points use the repository's locked dependencies and load
`clients/native/.build/media.so` by its location. Rebuild it after updating.
`make -C clients/native clean` removes this build product.

## Offline test

The replay command generates a moving 720p test pattern with alternating
dark and light markers. It passes FFmpeg's output through the launcher's
actual IVF and Annex B packet readers, wraps the payloads in VM messages
and checks the marker on every decoded RGB surface. No sign-in, VM, GPU,
personal library, recording or sound device is needed. The tests also
exercise a dummy SDL window and sound device, both video headers, encoder
changes, malformed messages, PCM and Opus. They start the real CLI on dummy
SDL drivers to verify private input, reconnect and transfer handling. A
virtual gamepad test skips hosts with controllers already attached.

The smoke test's unpaced median includes parsing, a padded packet copy,
software decoding and conversion to an offscreen SDL surface. Frames are
submitted one at a time. It excludes fixture creation, transport, display
synchronization and scanout. It cannot establish input latency.

The desktop rendering path uploads the decoded planes to OpenGL 3.2 textures
and converts them in one shader, letterboxed to the window. Without a usable
OpenGL driver it falls back to SDL's renderer. The hardware decoder path
downloads frames before upload. Copy counters cover explicit payload bytes and
exclude padding, driver-internal work and any implicit SDL conversions.
Stage timers measure calls on the CPU. A returned draw or present call
does not establish when light reached a viewer.

## Try it without a GPU or real account

```sh
.venv/bin/python -m clients.native.demo
.venv/bin/python -m clients.native.demo --codec h264
.venv/bin/python -m clients.native.demo --window
```

The first two commands sign a temporary player into a local OIDC test
provider, verify the throwaway CA, select a granted **simulated** VM,
claim it, send Space down and up through the library and check the dark,
lit and dark pictures on the SDL surface. The third opens the same test
card in a window. Hold Space to light the panel and press F12 to exit.
There is no game or hardware timing claim in this simulation.

For the actual invitation and returning-player pages on the same simulated
game, install `libnss3-tools` (for `certutil`) and use sandboxed Chromium.

```sh
.venv/bin/python -m playwright install chromium --only-shell
.venv/bin/python -m clients.native.demo --browser-login
```

Both the browser test and the paired benchmarks require a working Chromium
sandbox. If local policy supports a different trusted headless shell, set
`VIRTAX_TEST_CHROMIUM` to its absolute executable path. Only disposable tests
use this setting. The sign-in test first requires an untrusted certificate
error. It provisions the throwaway CA in new NSS databases under a temporary
browser home. It redeems an invitation, signs out, opens a separate profile
and signs a test player back in. The native client validates the temporary
cookie and verifies the server against the same CA. The test removes the
browser home on exit and leaves the system and user trust stores alone.
With that setting, the native tests also pair the desktop app from an invite on the
library's real pages, play a simulated game and remove the app on the Account page.

## Connect from the command line

For the [disposable owner demo](../../examples/launcher/VM-GAMES.md#run-a-separate-demo)
or a private loopback library, run

```sh
.venv/bin/python -m clients.native --game slipstream
```

Paste the full private link **at the hidden prompt**. For a remote owner
host, forward its loopback port over SSH first. Only localhost or 127.0.0.1
bookmarks with an explicit port are accepted. To read an existing private
link file, set `VM_LINK_FILE` to its *filename* and run

```sh
.venv/bin/python -m clients.native --link-stdin --game slipstream < "$VM_LINK_FILE"
```

For an [invited player](../../examples/launcher/ACCOUNTS.md), accept the
invitation once in the normal browser. Install Playwright's full Chromium
on the client and run

```sh
.venv/bin/python -m playwright install chromium
.venv/bin/python -m clients.native --account
```

Enter the HTTPS origin at the prompt. Complete sign-in in the new sandboxed
browser window. Leave **Remember this device** unchecked. Only this fresh
profile's temporary Virtax session cookie goes to the native client, in
memory. No existing browser profile or provider cookie is imported. The
window closes after login. The account server and provider need trusted
certificates. If sandboxed Chromium or provider sign-in is unavailable,
use the normal browser. Never disable these protections.

Leave out `--game` to select a VM game in the terminal. Use the browser
for desktop games, settings, invitations and ending a game. A new VM is
requested without a standing reservation. A paused game resumes in place.
The client checks its decoder and display before requesting a VM. The
window stays hidden during preparation and transfer confirmation, including
with `--fullscreen`. Moving an active game requires typing `MOVE` in the
terminal for that particular viewer. Redirected credentials cannot approve
a move. A newer attachment cancels the request. A dropped
connection retries only the same session and stops if another viewer
has played, access was removed, or the game ended. The server rechecks
the last viewer at attachment under its session lock. Servers predating
this optional check only support the client-side status check, so update
both ends to cover an intervening play and pause. Closing the window
releases controls, leaves the VM paused and attempts to sign out the
temporary account session. End the VM in the library to discard progress.

## Play

| Control | Action |
| --- | --- |
| F9 | Mute or enable sound |
| F10 | Capture or free the mouse. In supported imported games, follow cursor visibility |
| Escape when captured | Release the pointer |
| F11 | Toggle desktop fullscreen |
| F12 or controller Back | Pause and exit |
| Slipstream | R or Start to fly, arrows or left stick to steer, Space, A or right trigger to boost |
| Vector Range | Move the mouse or right stick to aim, click, A or right trigger to fire, R or Y to reset |

Physical keyboard positions match the web player. For imported games with
automatic mouse support, click inside the picture to aim. The guest uses
the absolute position in menus and local movement for camera turns. F10
also captures the pointer while the guest hides its cursor, so you can
keep turning at a window edge. Escape frees a captured pointer. On older
servers, F10 toggles capture manually. A focus change releases held controls
and clears the click that enabled aiming. Let the controller rest before
returning to play. Range and imported games can play 48 kHz stereo PCM
or Opus. Slipstream is silent. No microphone input is requested.

The initial stream is 60 fps balanced 8-bit AV1. `--codec auto` tests each
decoder with a small still picture first. It then asks for 10-bit AV1, 8-bit
AV1 or H.264, in that order, and moves to the next one if the real stream
can't be decoded. At 120 fps it asks for 10-bit only if the GPU decodes it.
Also try `--codec h264`, `--fps 120`, `--quality economy`, `--fullscreen`,
`--vsync` or `--mute`. The default
`--decoder auto` tries CUDA, VA-API and then software. Force `--decoder cpu`
for a software client. Use `--decoder cuda` or `--decoder vaapi` to make a
missing hardware path fail explicitly during testing. The renderer, driver,
FFmpeg build and device determine what is available. FFmpeg before 7.0
mislabels the color matrix of AV1 frames from its hardware decoders. The
client reads the correct value from the first keyframe with the CPU decoder.

## Picture and sound

10-bit AV1 keeps smooth gradients smooth. The shader works on all ten bits and
applies the stream's own matrix, range and chroma position. Most desktops show
eight bits per color, so it then spreads the remainder over an 8x8 pattern.
The server makes these pictures from an 8-bit game, so the gain is in the
encoding, not in the source. This is standard dynamic range. HDR needs its own
negotiation with the server, and a stream tagged as HDR is refused.

Sound comes from the server's clock. A playback device runs slightly faster
or slower, so a plain queue slowly empties or grows. The player resamples by
up to 1% to hold 15 to 80 ms in the queue, depending on how evenly packets
arrive. Simulated clocks that differ by 300 parts per million stay in step
for an hour. Nothing here measures a real speaker.

If the graphics device is reset or removed, the window is rebuilt with the
last picture and play continues without a new keyframe. The tests simulate
this loss. No test has removed a real GPU.

## Compare with Chromium

The [paired replay and measurement notes](MEASUREMENTS.md) include exact
commands, results for both codecs, accounting boundaries and limitations.
These tests use generated packets and a temporary library. They do not need
access to a real game or credentials.

On a prepared GB10, the [disposable VM comparison](VM-TRIALS.md) runs an
invited sign-in test or alternating real VM sessions for the two viewers.
It requires the existing shared hardware lock.
