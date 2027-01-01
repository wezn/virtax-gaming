#!/usr/bin/env bash
# Build Mesa's OpenGL over Vulkan for imported Windows games, into a private
# directory. Ubuntu 24.04's Mesa 25.2.8 cannot turn vertical sync off once a
# game has its window. This uses the source and tools of the Venus lab.
set -euo pipefail
umask 077
[[ $# == 1 ]] || { echo 'Usage: opengl-build.sh OUTPUT' >&2; exit 1; }
root=$(cd "$(dirname "$0")/../.." && pwd)
lab=$(realpath "${VIRTAX_SRC:-$root/../virtax-gpu}")/worker/gpu/virgl/.build/venus-lab/guest
[[ -f "$lab/mesa_26.3.3.orig.tar.xz" && -x "$lab/tools/bin/meson" ]] || {
    echo 'Build the Venus lab first with make -C worker/gpu/virgl venus-guest in the Virtax checkout' >&2
    exit 1
}
mkdir -p "$1"
out=$(realpath "$1")
arch=$(dpkg-architecture -qDEB_HOST_MULTIARCH)
tmp=$(mktemp -d "$out/build-XXXXXXXX")
trap 'rm -rf "$tmp"' EXIT
cd "$tmp"
echo "36d5dd6f96244ceb3ab27e93cd20da63c8c57800151d032955d4d7adc81df025  $lab/mesa_26.3.3.orig.tar.xz" |
    sha256sum -c --quiet
tar xf "$lab/mesa_26.3.3.orig.tar.xz"
cp -a "$lab/usr" usr
mkdir packages
(
    cd packages
    apt-get download libglvnd-dev libglvnd-core-dev libegl-dev libgl-dev libglx-dev libgles-dev \
        libopengl-dev libx11-dev libxcb1-dev x11proto-dev libxau-dev libxdmcp-dev zlib1g-dev \
        libzstd-dev libexpat1-dev libxxf86vm-dev \
        libegl1 libgl1 libglx0 libglvnd0 libgles2
)
for package in packages/*.deb; do dpkg-deb -x "$package" .; done
lib=$tmp/usr/lib/$arch
sed -i "s|^prefix=.*|prefix=$tmp/usr|" "$lib"/pkgconfig/*.pc usr/share/pkgconfig/*.pc
# Development packages link to libraries from the runtime packages.
for link in "$lib"/*.so; do
    if [[ -L $link && ! -e $link ]]; then
        target=/lib/$arch/$(basename "$(readlink "$link")")
        if [[ -f $target ]]; then ln -sfn "$target" "$link"; fi
    fi
done
export PYTHONDONTWRITEBYTECODE=1 PATH=$lab/tools/bin:$PATH
export PKG_CONFIG_PATH=$lib/pkgconfig:$tmp/usr/share/pkgconfig
export CPATH=$tmp/usr/include:/usr/include/xcb LIBRARY_PATH=$lib
meson setup build mesa-26.3.3 --buildtype=release --wrap-mode=nodownload \
    -Dplatforms=x11 -Dgallium-drivers=zink -Dvulkan-drivers= -Dllvm=disabled \
    -Dglx=disabled -Dgbm=disabled -Degl=enabled -Dopengl=true -Dgles1=disabled \
    -Dgles2=enabled -Dglvnd=enabled -Dvideo-codecs= -Dbuild-tests=false -Ddisplay-info=disabled
nice -n 10 ninja -C build -j"${JOBS:-4}" src/egl/libEGL_mesa.so.0.0.0 src/gallium/targets/dri/libgallium-26.3.3.so
mkdir ready
cp -L "$lib"/lib{EGL,GL,GLX,GLESv2,GLdispatch}.so.[0-9] ready/
strip -o ready/libEGL_mesa.so.0 build/src/egl/libEGL_mesa.so.0.0.0
strip -o ready/libgallium-26.3.3.so build/src/gallium/targets/dri/libgallium-26.3.3.so
cp build/src/egl/50_mesa.json ready/
rm -rf "$out/ready"
mv ready "$out/ready"
