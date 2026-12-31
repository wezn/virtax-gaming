#!/usr/bin/env bash
# Build the optional ARM64 runtime for the built-in game from local inputs.
# Do not install a driver or modify an installed worker or Wine prefix.
set -euo pipefail
umask 077
root=$(cd "$(dirname "$0")/../.." && pwd)
if [[ $# != 1 ]]; then
    echo "Usage: $0 /path/to/DXVK-v3.2.1-source" >&2
    exit 1
fi
dxvk=$(realpath "$1")
virtax=$(realpath "${VIRTAX_SRC:-$root/../virtax-gpu}")
venus=$virtax/worker/gpu/virgl/.build/venus-lab
packages=$(realpath "${HANGOVER_PACKAGES:-$root/.build/overwatch/hangover}")
jobs=${JOBS:-4}
lab=$root/.build/venus-gamecast
worker_target=$(realpath -m "${CARGO_TARGET_DIR:-$lab/range-worker-build}")
mkdir -p "$lab"
work=$(mktemp -d "$lab/arm-build-XXXXXXXX")
trap 'rm -rf "$work"' EXIT
for tool in meson ninja arm64ec-w64-mingw32-g++ llvm-strip glslang cargo; do
    command -v "$tool" >/dev/null || { echo "Missing $tool" >&2; exit 1; }
done
test -e "$venus/.ready" || { echo 'Build the Virtax Venus lab first' >&2; exit 1; }
test "$(git -C "$dxvk" rev-parse HEAD)" = 83247ae03db742faee609d31619a86dcdbfe0a3e
git -C "$dxvk" diff --quiet HEAD --ignore-submodules=none
submodules=$(git -C "$dxvk" submodule status --recursive)
if grep -q '^[^ ]' <<<"$submodules"; then
    echo 'Initialize the DXVK submodules at their pinned revisions' >&2
    exit 1
fi
(
    cd "$packages"
    sha256sum -c - <<'SUMS'
0578fc3356cbfdb678f76d081be02fe622b775aaae41a69d84842d4b7d2dfc61  hangover-wine_12.0-rc3~noble_arm64.deb
9f7fe3960eef594e71f14be75469c63bc0c000a400231fda9a654d5705d81652  hangover-libarm64ecfex_12.0-rc3_arm64.deb
653c4b6d0a6ccf66011b0ade527a50998fbba8a3668f0d994a5a7c40a64d0516  hangover-libwow64fex_12.0-rc3_arm64.deb
SUMS
    for deb in hangover-wine_12.0-rc3~noble_arm64.deb hangover-{libarm64ecfex,libwow64fex}_12.0-rc3_arm64.deb; do
        dpkg-deb -x "$deb" "$work/wine"
    done
)
cd "$work"
mv wine/usr armwine
# Keep ARM64X metadata and relocation information intact.
find armwine/lib/wine/aarch64-windows -maxdepth 1 -type f \
    \( -name '*.dll' -o -name '*.exe' -o -name '*.sys' -o -name '*.drv' -o -name '*.cpl' \
       -o -name '*.acm' -o -name '*.ocx' -o -name '*.ax' \) -exec llvm-strip --strip-debug -- {} +
meson setup build "$dxvk" --cross-file "$dxvk/build-arm64x.txt" --buildtype=release \
    --prefix="$work" --bindir=dxvk --libdir=dxvk --wrap-mode=nodownload \
    -Denable_d3d8=false -Denable_d3d9=false -Denable_d3d10=false -Dstrip=true -Db_ndebug=true
nice -n 10 ninja -C build -j "$jobs"
meson install --skip-subprojects -C build

# The regular renderer and its server remain untouched. Keep the two
# private binaries from one build together, including the proxy ABI.
archive="$venus/virglrenderer_1.3.0.orig.tar.bz2"
echo "088040d130eaa0458a978fe7867fbfb1fcf1fdff52bf3b27a00658828bc4189f  $archive" | sha256sum -c -
tar xf "$archive"
patch -p1 -d virglrenderer-1.3.0 < "$root/tools/windows/venus-allocator.patch"
native_path="/usr/bin:$PATH"
(
    arch=$(dpkg-architecture -qDEB_HOST_MULTIARCH)
    # Meson's renderer generators need the distro Python and PyYAML,
    # even if the DXVK toolchain has its own Python environment.
    export PATH="$native_path"
    export PKG_CONFIG_PATH="$venus/usr/lib/$arch/pkgconfig" PKG_CONFIG_SYSROOT_DIR="$venus"
    export CPATH="$venus/usr/include" LIBRARY_PATH="$venus/usr/lib/$arch"
    export PYTHONPATH="$venus/usr/lib/python3/dist-packages"
    /usr/bin/python3 "$venus/usr/bin/meson" setup renderer virglrenderer-1.3.0 \
        -Dvenus=true '-Dplatforms=[]' -Dvulkan-preload=false -Dbuildtype=release
    nice -n 10 ninja -C renderer -j "$jobs" server/virgl_render_server
)
mkdir -p host/renderer/server
install -s -m 700 renderer/server/virgl_render_server host/renderer/server/
install -s -m 700 renderer/src/libvirglrenderer.so.1 host/renderer/server/
nice -n 10 make -C "$virtax/worker/gpu" -j "$jobs" host BUILD="$work/gpu"
install -s -m 700 gpu/virtax-gpud host/
install -m 700 "$virtax/worker/local/gateway.py" "$virtax/worker/gpu/keeper.py" host/

# Match worker/local/build without replacing the shared profile. Use
# native tools for the worker even when LLVM-MinGW is first on PATH.
(
    cd "$virtax"
    tools=$virtax/target/arm64-tools/usr
    worker_path="$tools/bin:$tools/lib/go/bin:$HOME/.cargo/bin:$native_path"
    export GOTOOLCHAIN=local VIRTAX_NO_HOST_MODULE=1
    export CARGO_PROFILE_RELEASE_LTO=off CARGO_PROFILE_RELEASE_CODEGEN_UNITS=16
    export CARGO_PROFILE_RELEASE_OPT_LEVEL=2
    env PATH="$worker_path" nice -n 10 cargo build --locked --release -j "$jobs" \
        --target-dir "$worker_target" -p virtax-worker
)
install -s -m 700 "$worker_target/release/virtax-worker" host/

# Build everything before taking the lock. An interrupted install can
# leave the standard runtime selected, never half of a new ARM build.
bash "$root/tools/windows/venus-build.sh" --arm64-range "$work"
mv host range-arm64/
zstd -qt range-arm64/runtime.tar.zst
exec 9>"$lab/lock"
flock -n 9 || { echo 'Close active Windows VMs before replacing this runtime' >&2; exit 1; }
out="$lab/range-arm64"
if [[ -e "$out" ]]; then
    [[ -d "$out" && ! -L "$out" && -f "$out/runtime.tar.zst" ]]
    old=$(mktemp -d "$lab/previous-range-XXXXXXXX")
    mv -T "$out" "$old"
    echo "Previous Range build saved in $old"
fi
mv -T range-arm64 "$out"
