#!/bin/bash
# Started by the temporary Virtax guest's /opt/venus/run, inside its own Xvfb.
set -euo pipefail
[[ "$PWD" == /opt/venus && "$DISPLAY" == :1 && "$VK_DRIVER_FILES" == "$PWD/virtio_icd.json" ]]
lab=$PWD
export HOME=$lab/home XDG_RUNTIME_DIR=$lab/runtime WINEPREFIX=$lab/prefix
export PULSE_SERVER="unix:$lab/runtime/pulse-lab" PULSE_SINK=lab PULSE_SOURCE=lab.monitor
export PATH=$lab/build:$PATH
export BOX64_PATH=$lab/wine-11.0-staging-amd64-wow64/bin:/usr/bin BOX64_LD_LIBRARY_PATH=$lab/box64/x64lib
export BOX64_NOBANNER=1 BOX64_LOG=0 WINEDEBUG=-all WINEDLLOVERRIDES="mscoree,mshtml="
export WINE=$lab/wine-11.0-staging-amd64-wow64/bin/wine BOX64=$lab/build/box64
unset DBUS_SESSION_BUS_ADDRESS
if [[ ${1:-} == --init ]]; then
    status=0
    timeout -k 2 50 box64 "$WINE" wineboot -i >boot.log 2>&1 || status=$?
    if [[ $status == 137 ]]; then
        # The first Wine client can be terminated while the prefix is still
        # being initialized in another process. Wait for it and require a
        # successful second client before accepting the new prefix.
        echo "Initial Wine client terminated. Waiting for prefix initialization."
        timeout -k 2 30 box64 "${WINE%/*}/wineserver" -w >>boot.log 2>&1
        test -s "$WINEPREFIX/system.reg"
        timeout -k 2 25 box64 "$WINE" cmd.exe /c echo VIRTAX_READY >ready.log 2>&1
        grep -q '^VIRTAX_READY' ready.log
    elif [[ $status != 0 ]]; then
        tail -12 boot.log >&2
        exit "$status"
    fi
    exit 0
fi
# Keep diagnostics available to the worker if either stage of launch fails.
trap 'touch "$lab/failed"; exec sleep infinity' EXIT
mkdir -m 700 "$HOME" "$XDG_RUNTIME_DIR"
mkdir -p /etc/fonts /usr/share/fonts/truetype
mv fonts/* /usr/share/fonts/truetype/
echo '<fontconfig><dir>/usr/share/fonts</dir><cachedir>/var/cache/fontconfig</cachedir></fontconfig>' > /etc/fonts/fonts.conf
export LD_LIBRARY_PATH=$lab/audio:$LD_LIBRARY_PATH PATH=$lab/audio:$PATH
pulseaudio -n --daemonize=no --exit-idle-time=-1 --dl-search-path="$lab/audio" \
    --load="module-null-sink sink_name=lab rate=48000 channels=2" \
    --load="module-native-protocol-unix socket=$lab/runtime/pulse-lab" >pulse.log 2>&1 &
audio=$!
for _ in {1..100}; do
    kill -0 "$audio" || { cat pulse.log; exit 1; }
    if pactl info >/dev/null 2>&1; then break; fi
    sleep .05
done
pactl info >/dev/null || { tail -12 pulse.log; exit 1; }
# Keep the same X server while the worker initializes the prefix. Wine's
# desktop process subscribes to raw mouse input on this display.
touch display-ready
until [[ -f initialized ]]; do sleep .1; done
cd game
export DXVK_LOG_LEVEL=info
native="dxgi,d3d11=n;$WINEDLLOVERRIDES"
WINEDLLOVERRIDES="$native" box64 "$WINE" d3d11.exe >probe.log 2>&1 || { tail -30 probe.log; exit 1; }
grep -F 'Found device: Virtio-GPU Venus (NVIDIA' probe.log
grep -F 'three 640x360 frames verified and presented' probe.log
if [[ -e "$lab/standalone" ]]; then
    cd "$lab/launch"
    shopt -s nullglob nocaseglob
    executables=(*.exe)
    [[ ${#executables[@]} == 1 ]]
    if [[ -e "$lab/native" ]]; then
        cp ../game/{d3d11,dxgi}.dll .
        export WINEDLLOVERRIDES="$native"
    fi
    # Keep serving when an installer hands off to another Windows process.
    # Its output stays inside the disposable guest.
    box64 "$WINE" "./${executables[0]}" >program.log 2>&1 &
    "$lab/relay" &
    wait -n "$audio" "$!"
    exit 1
fi
export WINEDLLOVERRIDES="$native"
box64 "$WINE" aim.exe >aim.log 2>&1 &
game=$!
for _ in {1..500}; do
    kill -0 "$game" || { tail -30 aim.log; exit 1; }
    if grep -q '^Ready' aim.log; then break; fi
    sleep .05
done
grep -F 'Found device: Virtio-GPU Venus (NVIDIA' aim.log
grep '^Ready' aim.log
"$lab/relay" &
wait -n "$audio" "$game" "$!"
