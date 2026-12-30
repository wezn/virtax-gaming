#!/usr/bin/env bash
# The archive is a local test dependency. Never include any host Wine prefix,
# game installation, authentication file, home directory or live desktop.
set -euo pipefail
umask 077
cd "$(dirname "$0")/../.."
root=$PWD
out=$root/.build/venus-gamecast
mkdir -p "$out/deps"
headers=$out/deps/usr/include/X11/extensions
if [[ ! -f "$out/deps/.ready" || ! -f "$headers/Xdamage.h" || ! -f "$headers/Xcomposite.h" ]]; then
    (
        cd "$out/deps"
        apt-get download libxext-dev libxtst-dev libxi-dev libxfixes-dev libxdamage-dev libxcomposite-dev libyuv-dev
        for package in ./*.deb; do dpkg-deb -x "$package" .; done
        touch .ready
    )
fi
tmp=$(mktemp -d "$out/build-XXXXXXXX")
trap 'rm -rf "$tmp"' EXIT
cd "$tmp"
mkdir game audio launch fonts
ow="$root/.build/overwatch"
mingw="$ow/sys/usr/x86_64-w64-mingw32"
for app in d3d11 aim; do
    clang --target=x86_64-w64-windows-gnu -DFRAME_MARKERS -O2 -isystem "$mingw/include" \
        -c "$root/tools/windows/$app.c" -o "$app.obj"
    "$ow/sys/usr/bin/lld-link-18" /entry:start /subsystem:console /nodefaultlib "$app.obj" \
        "$mingw"/lib/lib{kernel32,user32,d3d11,dxguid,d3dcompiler_47,winmm}.a "/out:game/$app.exe"
done
cp "$ow"/dxvk-3.2.1/x64/{dxgi,d3d11}.dll game/
cc -std=c11 -O3 -Wall -Wextra -Werror -I"$out/deps/usr/include" "$root/tools/windows/venus.c" \
    -l:libX11.so.6 -l:libXext.so.6 -l:libXtst.so.6 -l:libXdamage.so.1 -l:libXcomposite.so.1 -l:libyuv.so.0 -o relay
install -m 700 "$root/tools/windows/venus-guest.sh" app
cp /usr/share/fonts/truetype/dejavu/DejaVuSans.ttf fonts/
if [[ -f /usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc ]]; then
    cp /usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc fonts/
fi
# Include the PulseAudio runtime and its native protocol and null-sink modules.
pulse=$root/.build/stream-lab/sys/usr
lib=$pulse/lib/aarch64-linux-gnu
modules=$pulse/lib/pulse-16.1+dfsg1/modules
programs=("$pulse"/bin/{pulseaudio,parec,pactl} "$modules"/{module-null-sink,module-native-protocol-unix}.so)
cp -L "${programs[@]}" audio/
LD_LIBRARY_PATH="$lib:$lib/pulseaudio:$modules" ldd "${programs[@]}" > dependencies
if grep 'not found' dependencies >&2; then exit 1; fi
awk '$2 == "=>" && $3 ~ /^\// {print $3}' dependencies | sort -u | while read -r path; do
    case "${path##*/}" in libc.so.6|libpthread.so.0|libdl.so.2|libm.so.6) continue ;; esac
    cp -L "$path" audio/
done
tar -cf - game audio launch app relay fonts -C "$ow" \
    wine-11.0-staging-amd64-wow64/{bin,lib,share} box64/x64lib build/box64 |
    zstd -q -T1 -3 -o runtime.tar.zst
mv runtime.tar.zst "$out/runtime.tar.zst"
