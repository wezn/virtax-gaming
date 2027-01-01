#!/bin/sh
# Build the media libraries that the Windows and macOS apps bundle. Linux packages use
# the system's own. Only the decoders that the app needs are included, so every part
# stays under the LGPL or a permissive license.
# Usage: clients/native/packaging/libraries.sh PREFIX
# Needs a C compiler, pkg-config, make, CMake, Meson, Ninja, and NASM on x86-64.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../../.." && pwd)
mkdir -p "$1"
prefix=$(cd "$1" && pwd)
work=$prefix/build
mkdir -p "$work"
export PKG_CONFIG_PATH="$prefix/lib/pkgconfig"
export MACOSX_DEPLOYMENT_TARGET=12.0
jobs=$(getconf _NPROCESSORS_ONLN 2>/dev/null || echo 2)
python=${PYTHON:-python3}

unpack() { # name, license files
  (cd "$root" && "$python" -m clients.native.packaging.fetch "$1" "$work")
  rm -rf "$work/$1"
  mkdir "$work/$1"
  tar -xf "$work/$1.archive" -C "$work/$1" --strip-components 1
  cd "$work/$1"
  mkdir -p "$prefix/licenses/$1"
  # shellcheck disable=SC2086
  cp $2 "$prefix/licenses/$1/"
}

quiet="--buildtype=release --prefix=$prefix --libdir=lib --default-library=static -Db_staticpic=true"
unpack dav1d COPYING
# shellcheck disable=SC2086
meson setup out $quiet -Denable_tools=false -Denable_tests=false
ninja -C out install

unpack opus COPYING
# shellcheck disable=SC2086
meson setup out $quiet -Ddocs=disabled -Dtests=disabled -Dextra-programs=disabled
ninja -C out install

unpack sdl2 LICENSE.txt
patch -p1 <"$here/patches/sdl2.patch"
cp "$here/patches/sdl2.patch" "$prefix/licenses/sdl2/"
cmake -S . -B out -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$prefix" -DCMAKE_INSTALL_LIBDIR=lib \
  -DSDL_STATIC=OFF -DSDL_SHARED=ON -DSDL_TEST=OFF -DCMAKE_MACOSX_RPATH=ON
cmake --build out
cmake --install out

unpack ffmpeg "COPYING.LGPLv2.1 LICENSE.md"
set -- --enable-decoder=h264,libdav1d,av1
case $(uname -s) in
Darwin)
  set -- "$@" --enable-videotoolbox --enable-hwaccel=h264_videotoolbox,av1_videotoolbox \
    --install-name-dir=@rpath --extra-ldflags=-Wl,-headerpad_max_install_names
  ;;
MINGW* | MSYS*)
  set -- "$@" --enable-d3d11va --enable-w32threads \
    --enable-hwaccel=h264_d3d11va,h264_d3d11va2,av1_d3d11va,av1_d3d11va2 \
    --target-os=mingw64 --arch=x86_64 --extra-ldflags=-static-libgcc
  ;;
esac
# No GPL or nonfree parts. Nothing is picked up from this computer by accident.
./configure --prefix="$prefix" --disable-everything --disable-autodetect --disable-programs --disable-doc \
  --disable-network --disable-avformat --disable-avdevice --disable-avfilter --disable-swresample \
  --disable-static --enable-shared --disable-debug --enable-libdav1d --pkg-config-flags=--static "$@"
make -j"$jobs"
make install
echo "Built in $prefix"
