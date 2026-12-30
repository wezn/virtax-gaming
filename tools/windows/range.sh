#!/usr/bin/env bash
# Run inside a dedicated transient systemd unit so Wine helpers share its lifetime.
set -euo pipefail
umask 077
cd "$(dirname "$0")/../.."
root=$PWD
mkdir -p .build/stream-lab
cd .build/stream-lab
if [[ -e /tmp/.X94-lock || -e /tmp/.X11-unix/X94 ]]; then
    echo "Lab display :94 is already in use" >&2
    exit 1
fi
mkdir -p run home game
export LAB="$PWD" OW="$PWD/../overwatch"
export DISPLAY=:94 XAUTHORITY="$LAB/auth" XDG_RUNTIME_DIR="$LAB/run" HOME="$LAB/home"
export PATH="$LAB/sys/usr/bin:$OW/build:$PATH" LD_LIBRARY_PATH="$LAB/sys/usr/lib/pulse-16.1+dfsg1/modules:$LAB/sys/usr/lib/aarch64-linux-gnu:$LAB/sys/usr/lib/aarch64-linux-gnu/pulseaudio"
export PULSE_SERVER="unix:$LAB/run/pulse-lab" PULSE_SINK=lab PULSE_SOURCE=lab.monitor
export WINEPREFIX="$LAB/prefix" WINE="$OW/wine-11.0-staging-amd64-wow64/bin/wine" BOX64_LD_LIBRARY_PATH="$LAB/sys/usr/lib/pulse-16.1+dfsg1/modules:$OW/box64/x64lib"
export BOX64_PATH="$OW/wine-11.0-staging-amd64-wow64/bin:/usr/bin" BOX64_NOBANNER=1 BOX64_LOG=0
export WINEDEBUG=-all WINEDLLOVERRIDES="mscoree,mshtml=" VK_DRIVER_FILES=/usr/share/vulkan/icd.d/nvidia_icd.json
unset DBUS_SESSION_BUS_ADDRESS
rm -f link
touch "$XAUTHORITY"
xauth -f "$XAUTHORITY" add :94 . "$(mcookie)"
Xvfb :94 -screen 0 1920x1080x24 -auth "$XAUTHORITY" -nolisten tcp -noreset >xlog 2>&1 &
display_pid=$!
pulseaudio -n --daemonize=no --exit-idle-time=-1 \
    --dl-search-path="$LAB/sys/usr/lib/pulse-16.1+dfsg1/modules" \
    --load="module-null-sink sink_name=lab rate=48000 channels=2" \
    --load="module-native-protocol-unix socket=$LAB/run/pulse-lab" >pulselog 2>&1 &
pulse_pid=$!
for i in {1..100}; do
    kill -0 "$display_pid" "$pulse_pid"
    if xdpyinfo >/dev/null 2>&1 && pactl info >/dev/null 2>&1; then break; fi
    sleep .1
done
xdpyinfo >/dev/null
pactl info >/dev/null
M="$OW/sys/usr/x86_64-w64-mingw32"
clang --target=x86_64-w64-windows-gnu -O2 -isystem "$M/include" -c "$root/tools/windows/aim.c" -o aim.obj
"$OW/sys/usr/bin/lld-link-18" /entry:start /subsystem:console /nodefaultlib aim.obj \
    "$M"/lib/lib{kernel32,user32,d3d11,dxguid,d3dcompiler_47,winmm}.a /out:game/aim.exe
cp "$OW"/dxvk-3.2.1/x64/{dxgi,d3d11}.dll game/
if [[ ! -f $WINEPREFIX/system.reg ]]; then
    box64 "$WINE" wineboot -i >boot.log 2>&1
fi
export WINEDLLOVERRIDES="dxgi,d3d11=n;$WINEDLLOVERRIDES"
cd game
box64 "$WINE" aim.exe >../aim.log 2>&1 &
game_pid=$!
cd "$root"
for i in {1..450}; do
    kill -0 "$game_pid"
    if grep -q '^Ready' "$LAB/aim.log"; then break; fi
    sleep .1
done
grep -q '^Ready' "$LAB/aim.log"
.venv/bin/python -m tools.gamecast "$@" &
wait -n
