#!/usr/bin/env bash
# Cross-compile the original compatibility fixtures. Nothing is downloaded
# except Ubuntu's MinGW headers and import libraries, on first use.
set -euo pipefail
umask 077
cd "$(dirname "$0")/../../.."
root=$PWD
out=$root/.build/compat
deps=$out/deps
mkdir -p "$deps"
lld=$(command -v lld-link-18 || command -v lld-link || echo "$root/.build/overwatch/sys/usr/bin/lld-link-18")
[[ -x $lld ]] || { echo 'Install lld-18' >&2; exit 1; }
if [[ ! -f $deps/.ready ]]; then
    (
        cd "$deps"
        apt-get download mingw-w64-common mingw-w64-x86-64-dev mingw-w64-i686-dev
        for package in ./*.deb; do dpkg-deb -x "$package" .; done
        touch .ready
    )
fi
tmp=$(mktemp -d "$out/build-XXXXXXXX")
trap 'rm -rf "$tmp"' EXIT
src=$root/tools/windows/fixtures

# name, architecture, backend source, definitions, import libraries
fixture() {
    local name=$1 arch=$2 source=$3 define=$4 libs=() lib triple
    shift 4
    local link=(/subsystem:console /nodefaultlib)
    if [[ $arch == x86 ]]; then
        triple=i686-w64-mingw32
        link+=(/safeseh:no)
    else
        triple=x86_64-w64-mingw32
    fi
    local clang=(clang "--target=${triple%-mingw32}-windows-gnu" -std=c11 -O2 -Wall -Wextra -Werror
        -Wno-unused-parameter -Wno-missing-field-initializers -Wno-missing-braces -isystem "$deps/usr/$triple/include")
    for define in $define; do clang+=("-D$define"); done
    "${clang[@]}" -c "$src/course.c" -o "$tmp/course.obj"
    "${clang[@]}" -c "$src/$source.c" -o "$tmp/backend.obj"
    for lib in kernel32 user32 gdi32 dsound dinput8 winmm dxguid msvcrt "$@"; do
        libs+=("$deps/usr/$triple/lib/lib$lib.a")
    done
    "$lld" /entry:start "${link[@]}" "$tmp"/{course,backend}.obj "${libs[@]}" "/out:$tmp/$name.exe"
}
fixture d3d11-x64 x64 d3d11 '' d3d11 d3dcompiler_47
fixture d3d11-x86 x86 d3d11 '' d3d11 d3dcompiler_47
fixture d3d10-x64 x64 d3d11 USE_D3D10 d3d10 d3dcompiler_47
fixture d3d9-x64 x64 d3d9 '' d3d9 d3dcompiler_47
fixture d3d9-x86 x86 d3d9 '' d3d9 d3dcompiler_47
fixture d3d8-x86 x86 d3d9 USE_D3D8 d3d8
fixture d3d12-x64 x64 d3d12 '' d3d12 dxgi d3dcompiler_47
fixture opengl-x64 x64 opengl '' opengl32
fixture opengl-x86 x86 opengl '' opengl32
fixture ddraw-x86 x86 ddraw '' ddraw
# These wait for the display instead of keeping their own time.
fixture d3d12-vsync-x64 x64 d3d12 VSYNC d3d12 dxgi d3dcompiler_47
fixture d3d11-vsync-x64 x64 d3d11 VSYNC d3d11 d3dcompiler_47
fixture d3d9-vsync-x86 x86 d3d9 VSYNC d3d9 d3dcompiler_47
fixture opengl-vsync-x64 x64 opengl VSYNC opengl32
# A standalone, repeatable camera path for frame times. See tools/launcher/frames.py.
for arch in x64 x86; do
    triple=x86_64-w64-mingw32 link=()
    if [[ $arch == x86 ]]; then triple=i686-w64-mingw32 link=(/safeseh:no); fi
    clang "--target=${triple%-mingw32}-windows-gnu" -std=c11 -O2 -Wall -Wextra -Werror \
        -Wno-unused-parameter -Wno-missing-field-initializers -Wno-missing-braces \
        -isystem "$deps/usr/$triple/include" -c "$src/tour.c" -o "$tmp/tour.obj"
    libs=()
    for lib in kernel32 user32 d3d11 d3dcompiler_47 dxguid winmm msvcrt; do libs+=("$deps/usr/$triple/lib/lib$lib.a"); done
    "$lld" /entry:start /subsystem:console /nodefaultlib "${link[@]}" "$tmp/tour.obj" "${libs[@]}" "/out:$tmp/tour-$arch.exe"
done
mkdir -p "$out/fixtures"
mv "$tmp"/*.exe "$out/fixtures/"
echo "Fixtures in $out/fixtures"
