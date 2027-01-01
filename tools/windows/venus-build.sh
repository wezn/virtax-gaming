#!/usr/bin/env bash
# The archive is a local test dependency. Never include any host Wine prefix,
# game installation, authentication file, home directory or live desktop.
set -euo pipefail
umask 077
cd "$(dirname "$0")/../.."
root=$PWD
out=$root/.build/venus-gamecast
mkdir -p "$out/deps"
if [[ $# == 2 && $1 == --gamecast-vmm ]]; then
    # Opt in only for private game VMs. The installed worker stays unchanged.
    [[ -f "$2" && -x "$2" ]] || { echo 'Expected a built virtax-vmm' >&2; exit 1; }
    tmp=$(mktemp -d "$out/vmm-XXXXXXXX")
    trap 'rm -rf "$tmp"' EXIT
    install -m 700 "$2" "$tmp/virtax-vmm"
    cat > "$tmp/gamecast-vmm" <<'EOF'
#!/bin/sh
export VIRTAX_GAMECAST=1
exec "$(dirname "$0")/virtax-vmm" "$@"
EOF
    chmod 700 "$tmp/gamecast-vmm"
    mv "$tmp/virtax-vmm" "$out/"
    mv "$tmp/gamecast-vmm" "$out/"
    exit 0
fi
arm=
if [[ $# == 2 && $1 == --arm64-range ]]; then
    arm=$(realpath "$2")
    [[ -x "$arm/armwine/bin/wine" && -x "$arm/armwine/bin/wineserver" ]]
    [[ -f "$arm/dxvk/d3d11.dll" && -f "$arm/dxvk/dxgi.dll" ]]
elif [[ $# != 0 ]]; then
    echo 'Usage: venus-build.sh [--gamecast-vmm BINARY | --arm64-range DEPS]' >&2
    exit 1
fi
headers=$out/deps/usr/include/X11/extensions
if [[ ! -f "$out/deps/.ready" || ! -f "$headers/Xdamage.h" || ! -f "$headers/Xcomposite.h" ]]; then
    (
        cd "$out/deps"
        apt-get download libxext-dev libxtst-dev libxi-dev libxfixes-dev libxdamage-dev libxcomposite-dev libyuv-dev
        for package in ./*.deb; do dpkg-deb -x "$package" .; done
        touch .ready
    )
fi
gl=$out/deps/opengl-26.3.3
if [[ -z "$arm" && ! -d "$gl/ready" ]]; then
    # Native Mesa for OpenGL games. Box64 calls it directly, and its Zink
    # driver draws through the same Vulkan device as DXVK.
    bash "$root/tools/windows/opengl-build.sh" "$gl"
fi
d3d12=$out/deps/vkd3d-proton-3.2
if [[ -z "$arm" && ! -f "$d3d12/.ready" ]]; then
    # Direct3D 12 over the same Vulkan device. Wine's own d3d12 does not
    # accept DXVK's graphics adapter.
    rm -rf "$d3d12"
    mkdir "$d3d12"
    curl -fsSL --retry 3 -o "$d3d12/download" \
        https://github.com/HansKristian-Work/vkd3d-proton/releases/download/v3.2/vkd3d-proton-3.2.tar.zst
    echo "48c7bec7ce0846d045d97998a66a9d1a34bc7643ef6dae75a3cb81e810d08d9b  $d3d12/download" | sha256sum -c --quiet
    tar --zstd -xf "$d3d12/download" -C "$d3d12" --strip-components=1 --no-same-owner
    rm "$d3d12/download"
    touch "$d3d12/.ready"
fi
if [[ -z "$arm" && ! -f "$out/deps/usr/include/vulkan/vk_icd.h" ]]; then
    (
        cd "$out/deps"
        apt-get download libvulkan-dev
        dpkg-deb -x libvulkan-dev_*.deb .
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
if [[ -n "$arm" ]]; then
    # Keep this runtime and its prepared disk separate. The application
    # and probe remain the same x86-64 Windows executables.
    cp "$arm"/dxvk/{dxgi,d3d11}.dll game/
else
    # The portable fixture stays on the host until explicitly selected.
    clang --target=x86_64-w64-windows-gnu -Dstart=launch_game -DMENU_KEY -O2 -isystem "$mingw/include" \
        -c "$root/tools/windows/aim.c" -o portable.obj
    clang --target=x86_64-w64-windows-gnu -O2 -isystem "$mingw/include" \
        -c "$root/tools/windows/portable_check.c" -o check.obj
    "$ow/sys/usr/bin/lld-link-18" /entry:start /subsystem:console /nodefaultlib portable.obj check.obj \
        "$mingw"/lib/lib{kernel32,user32,d3d11,dxguid,d3dcompiler_47,winmm}.a /out:portable-check.exe
    mv portable-check.exe "$out/"
    cp "$ow"/dxvk-3.2.1/x64/{dxgi,d3d11}.dll game/
    # The builder installs these in its Wine prefix for imported games.
    mkdir dxvk
    cp -r "$ow"/dxvk-3.2.1/{x64,x32} dxvk/
    cp "$d3d12"/x64/{d3d12,d3d12core}.dll dxvk/x64/
    # Stands in front of Mesa's Vulkan driver in imported games.
    mkdir present
    cc -std=c11 -O2 -Wall -Wextra -Werror -fPIC -shared -fvisibility=hidden -I"$out/deps/usr/include" \
        "$root/tools/windows/present.c" -o present/libvirtax_present.so
    cc -std=c11 -O2 -Wall -Wextra -Werror -I"$out/deps/usr/include" "$root/tools/windows/gpu_check.c" \
        -l:libvulkan.so.1 -o present/gpu-check
    printf '{"file_format_version":"1.0.1","ICD":{"library_path":"%s","api_version":"1.4.0"}}\n' \
        /opt/venus/present/libvirtax_present.so > present/icd.json
fi
cc -std=c11 -O3 -Wall -Wextra -Werror -I"$out/deps/usr/include" "$root/tools/windows/venus.c" \
    -l:libX11.so.6 -l:libXext.so.6 -l:libXtst.so.6 -l:libXfixes.so.3 -l:libXdamage.so.1 -l:libXcomposite.so.1 -l:libyuv.so.0 -o relay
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
if [[ -n "$arm" ]]; then
    runtime=(--exclude='*.a' -C "$arm" armwine/bin/{wine,wineserver} armwine/lib/wine/{aarch64-unix,aarch64-windows} armwine/share/wine)
    # The caller publishes the archive together with its matching host
    # binaries. A failed build must not change the active guest.
    out="$arm/range-arm64"
    mkdir "$out"
else
    runtime=(-C "$ow" wine-11.0-staging-amd64-wow64/{bin,lib,share} box64/x64lib build/box64)
fi
if [[ -d dxvk ]]; then
    mkdir opengl
    cp "$gl"/ready/* opengl/
    LD_LIBRARY_PATH="$gl/ready" ldd opengl/*.so* > dependencies
    if grep 'not found' dependencies >&2; then exit 1; fi
    awk '$2 == "=>" && $3 ~ /^\// {print $3}' dependencies | sort -u | while read -r path; do
        name=${path##*/}
        case "$name" in libc.so.6|libpthread.so.0|libdl.so.2|libm.so.6) continue ;; esac
        [[ -e "opengl/$name" ]] || cp -L "$path" opengl/
    done
    runtime=(dxvk opengl present "${runtime[@]}")
fi
tar -cf - game audio launch app relay fonts "${runtime[@]}" |
    zstd -q -T1 -3 -o runtime.tar.zst
mv runtime.tar.zst "$out/runtime.tar.zst"
