#!/usr/bin/env bash
# Run inside a dedicated transient systemd unit so Wine helpers share its lifetime.
set -euo pipefail
umask 077
cd "$(dirname "$0")/../.."
root=$PWD
app=
session=.build/stream-lab
resolution=1920x1080
desktop=false
markers=()
if [[ ${1:-} == --qhd ]]; then
    resolution=2560x1440
    shift
fi
if [[ ${1:-} == --desktop ]]; then
    desktop=true
    session=.build/gamecast-desktop
    shift
elif [[ ${1:-} == --frame-ids ]]; then
    markers=(-DFRAME_MARKERS)
    shift
elif [[ ${1:-} == --app ]]; then
    app=$(realpath -e "${2:?provide a trusted local Windows executable}")
    [[ -f "$app" && ${app,,} == *.exe ]] || exit 2
    session=.build/gamecast-windows
    shift 2
fi
mkdir -p "$session"
cd "$session"
exec 9>"$root/.build/gamecast-display.lock"
flock -n 9 || exit 1

if [[ -e /tmp/.X94-lock || -e /tmp/.X11-unix/X94 ]]; then
    echo "Lab display :94 is already in use" >&2
    exit 1
fi
mkdir -p run home game
export LAB="$PWD" OW="$PWD/../overwatch"
export DISPLAY=:94 XAUTHORITY="$LAB/auth" XDG_RUNTIME_DIR="$LAB/run" HOME="$LAB/home"
deps="$root/.build/stream-lab/sys"
export PATH="$deps/usr/bin:$OW/build:$PATH" LD_LIBRARY_PATH="$deps/usr/lib/pulse-16.1+dfsg1/modules:$deps/usr/lib/aarch64-linux-gnu:$deps/usr/lib/aarch64-linux-gnu/pulseaudio"
export PULSE_SERVER="unix:$LAB/run/pulse-lab" PULSE_SINK=lab PULSE_SOURCE=lab.monitor
export WINEPREFIX="$LAB/prefix" WINE="$OW/wine-11.0-staging-amd64-wow64/bin/wine" BOX64_LD_LIBRARY_PATH="$deps/usr/lib/pulse-16.1+dfsg1/modules:$OW/box64/x64lib"
export BOX64_PATH="$OW/wine-11.0-staging-amd64-wow64/bin:/usr/bin" BOX64_NOBANNER=1 BOX64_LOG=0
export WINEDEBUG=-all WINEDLLOVERRIDES="mscoree,mshtml=" VK_DRIVER_FILES=/usr/share/vulkan/icd.d/nvidia_icd.json
unset DBUS_SESSION_BUS_ADDRESS
rm -f link
touch "$XAUTHORITY"
xauth -f "$XAUTHORITY" add :94 . "$(mcookie)"
Xvfb :94 -screen 0 "${resolution}x24" -auth "$XAUTHORITY" -nolisten tcp -noreset >xlog 2>&1 &
display_pid=$!
pulseaudio -n --daemonize=no --exit-idle-time=-1 \
    --dl-search-path="$deps/usr/lib/pulse-16.1+dfsg1/modules" \
    --load="module-null-sink sink_name=lab rate=48000 channels=2" \
    --load="module-native-protocol-unix socket=$LAB/run/pulse-lab" >pulselog 2>&1 &
pulse_pid=$!
for _ in {1..100}; do
    kill -0 "$display_pid" "$pulse_pid"
    if xdpyinfo >/dev/null 2>&1 && pactl info >/dev/null 2>&1; then break; fi
    sleep .1
done
xdpyinfo >/dev/null
pactl info >/dev/null
if [[ $desktop == false && ! -f $WINEPREFIX/system.reg ]]; then
    box64 "$WINE" wineboot -i >boot.log 2>&1
fi
if [[ $desktop == true ]]; then
    cd "$root"
    .venv/bin/python -m tools.windows.desktop "$display_pid"
elif [[ -n "$app" ]]; then
    cd "$(dirname "$app")"
    if [[ -f d3d11.dll && -f dxgi.dll ]]; then
        export WINEDLLOVERRIDES="dxgi,d3d11=n;$WINEDLLOVERRIDES"
    fi
    box64 "$WINE" "$app" >"$LAB/app.log" 2>&1 &
    cd "$root"
else
    M="$OW/sys/usr/x86_64-w64-mingw32"
    clang --target=x86_64-w64-windows-gnu -O2 "${markers[@]}" -isystem "$M/include" -c "$root/tools/windows/aim.c" -o aim.obj
    "$OW/sys/usr/bin/lld-link-18" /entry:start /subsystem:console /nodefaultlib aim.obj \
        "$M"/lib/lib{kernel32,user32,d3d11,dxguid,d3dcompiler_47,winmm}.a /out:game/aim.exe
    cp "$OW"/dxvk-3.2.1/x64/{dxgi,d3d11}.dll game/
    export WINEDLLOVERRIDES="dxgi,d3d11=n;$WINEDLLOVERRIDES"
    cd game
    box64 "$WINE" aim.exe >../aim.log 2>&1 &
    game_pid=$!
    cd "$root"
    for _ in {1..450}; do
        kill -0 "$game_pid"
        if grep -q '^Ready' "$LAB/aim.log"; then break; fi
        sleep .1
    done
    grep -q '^Ready' "$LAB/aim.log"
fi
.venv/bin/python -m tools.gamecast "$@" &
relay_pid=$!
# A launcher may hand off to another process and exit.
if [[ $desktop == true || -n "$app" ]]; then
    wait -n "$display_pid" "$pulse_pid" "$relay_pid"
else
    wait -n
fi
