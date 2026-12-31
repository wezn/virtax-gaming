# Build the dedicated Range runtime

This optional build speeds up **Vector Range** on the ARM64 GPU host. The game is still an x86-64 Windows executable in its own offline Linux VM. ARM64 Wine runs the Windows APIs, FEX runs the x86-64 game code and ARM64X DXVK handles Direct3D 11. The standard Box64 runtime stays available for imported games and the standalone lab.

## Prepare the inputs

Start in the application checkout on the [prepared VM host](../../examples/launcher/VM-GAMES.md#prepare-a-host). Keep the matching Virtax checkout, the Venus lab build and the standard Windows runtime in place. The build uses their compiler inputs, guest graphics libraries and local virglrenderer 1.3.0 source archive. It needs the CUDA development tools used by the worker's GPU helper.

The tested build used Ubuntu 24.04 on ARM64 with the following local inputs.

- The Noble ARM64 packages from [Hangover 12.0-rc3](https://github.com/AndreRH/hangover/releases/tag/hangover-12.0-rc3). Extract the release archive into a private directory. Set `HANGOVER_PACKAGES` to that directory or use `.build/overwatch/hangover`. The script checks the names and SHA-256 digests of the Wine, libarm64ecfex and libwow64fex packages. It extracts them locally without installing them.
- [DXVK v3.2.1](https://github.com/doitsujin/dxvk/tree/v3.2.1) at commit `83247ae03db742faee609d31619a86dcdbfe0a3e` with its recursive submodules. Use a clean source checkout. Prebuilt x64 DLLs belong to the standard runtime.
- [LLVM-MinGW 20261215](https://github.com/mstorsjo/llvm-mingw/releases/tag/20261215), archive `llvm-mingw-20261215-ucrt-ubuntu-22.04-aarch64.tar.xz` with SHA-256 `8285046ceb5fb848bcdb8db2bdaef075725453b128ab339f8d4498140dd62eb5`. Add its `bin` to the build shell's PATH for the ARM64EC compiler and llvm-strip.
- Meson 1.13.1, Ninja, glslang 15.1.0, dpkg-dev, patch, zstd and the standard runtime's build tools. The private renderer uses the Venus lab's Meson and system Python.
- The matching Virtax worker build environment, including Rust, Go and bpf-linker. Use the toolchain and Go modules prepared for `worker/local/build` in the Virtax checkout. Cargo builds the private worker in `.build/venus-gamecast/range-worker-build` unless you set `CARGO_TARGET_DIR`.

## Build and verify

Use a shell with the above tools available. Set the paths in the first three lines to your own directories. The optional clone command is needed only for a new source tree.

```bash
export VIRTAX_SRC="$(realpath ../virtax-gpu)"
export HANGOVER_PACKAGES="$PWD/.build/overwatch/hangover"
dxvk="$PWD/.build/dxvk-range"
git clone --branch v3.2.1 --depth 1 --recurse-submodules https://github.com/doitsujin/dxvk.git "$dxvk"
JOBS=4 bash tools/windows/range-runtime.sh "$dxvk"
.venv/bin/python -m tools.launcher.vm_check --game range --prepare --probe
.venv/bin/python -m tools.launcher.vm_disk_test
.venv/bin/python -m tools.launcher.vm_bench --game range --once --fps 120 --runs 5 --samples 20
```

Keep the host idle during preparation and measurements. The script stages a complete directory before taking the exclusive Windows VM lock. If a Windows VM is open at installation time, the script exits without replacing the running build. The directory `.build/venus-gamecast/range-arm64` holds the archive, host helpers and a separate builder disk. No application installer, login, desktop profile or user game files are inputs. Leave these local build products out of distribution packages.

The first preparation creates the Wine prefix and exercises both shaders. Each measured on-demand launch then starts a new private worker and a fresh player VM. A valid run needs a new guest boot ID, the NVIDIA Venus device, both shader hits and a successful memory check. The [measurement guide](../../examples/launcher/MEASUREMENTS.md) distinguishes one-time preparation, on-demand launches and preloaded games.

## What changes during play

- The private worker creates all 16 taps and routes in a single iproute2 batch inside its own network namespace. It checks for the gateway, display and guest earlier during startup. The shared worker stays in place.
- The private Vulkan proxy starts its mapping device in parallel with guest startup. It joins the initialization thread before a map or shutdown. The patch applies only to the local renderer build with the Gamecast flag. The worker's installed graphics libraries are unchanged.
- While Windows starts, the host can prime the encoder with one discarded black frame. No game frame is requested until the guest checks pass. A preloaded opening is an independent picture from that verified, unplayed VM. It is consumed once. Resumes, a different VM and incompatible settings get their own live picture.
- The built-in game copies its completed D3D11 render target into a four-slot RAM buffer inside the guest. The capture process converts the latest complete frame to NV12 and retries if the writer could have reused its slot.
- Some Wine X11 drivers turn relative pointer deltas into desktop movement without reporting raw motion to the game. The built-in game reads relative aim, fire, reset and key changes from an ordered queue in the same guest RAM. A disconnect releases held controls before another writer can attach. Imported games keep their desktop capture and input paths.

## Return to the standard runtime

Close the Windows VMs, then move the entire optional directory aside under the same lock. Choose an unused destination. A previous optional build, if present, can also be restored as a complete directory under the lock.

```bash
(
  set -eu
  cd .build/venus-gamecast
  exec 9>lock
  flock -n 9
  test ! -e range-arm64.saved
  mv -T range-arm64 range-arm64.saved
)
.venv/bin/python -m tools.launcher.vm_check --game range --prepare
```

The next Vector Range worker selects the standard archive and its own clean disk. Neither operation changes the system worker or the private library settings.
