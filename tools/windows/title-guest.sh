#!/bin/bash
# Start one prepared title in its own, newly booted Virtax guest.
# The runtime of the Windows games supplies X, audio, the relay and Vulkan.
set -euo pipefail
[[ "$PWD" == /opt/venus && "$DISPLAY" == :1 && -s portable && -e range-copy ]]
lab=$PWD
# Keep diagnostics available to the worker if the title or a service exits.
trap 'touch "$lab/closed" "$lab/failed"; exec sleep infinity' EXIT
read -r type instance < portable || [[ -n "$type" ]]
state=/data/state
mkdir -p "$state/home" "$state/run"
chmod 755 /data "$state"
mkdir -p audio-run
export XDG_RUNTIME_DIR=$lab/audio-run
libraries=$lab/audio:$lab
sound=unix:/tmp/title-sound
# Only this VM's own programs can reach the socket.
HOME=$lab/audio-run LD_LIBRARY_PATH=$libraries "$lab/audio/pulseaudio" -n --daemonize=no --exit-idle-time=-1 \
    --dl-search-path="$lab/audio" \
    --load="module-null-sink sink_name=lab rate=48000 channels=2 norewinds=yes" \
    --load="module-native-protocol-unix socket=/tmp/title-sound auth-anonymous=1" >pulse.log 2>&1 &
audio=$!
export PULSE_SERVER=$sound PULSE_SINK=lab PULSE_SOURCE=lab.monitor
for _ in {1..500}; do
    kill -0 "$audio" || { cat pulse.log; exit 1; }
    if LD_LIBRARY_PATH=$libraries "$lab/audio/pactl" info >/dev/null 2>&1; then break; fi
    sleep .01
done
# Vertical sync would freeze a game on this display. See present.c.
export VK_DRIVER_FILES=$lab/present/icd.json
timeout -k 1 15 "$lab/present/gpu-check" >game/probe.log 2>&1 || { cat game/probe.log; exit 1; }
grep -F 'Found device: Virtio-GPU Venus (NVIDIA' game/probe.log
export USER=root LANG=C.UTF-8
unset DBUS_SESSION_BUS_ADDRESS

restore() {
    # Called once the title's own files are in place.
    if [[ -e "$lab/saves.tar.gz" ]]; then
        tar -xzf "$lab/saves.tar.gz" -C /data --no-same-owner --no-overwrite-dir
        rm "$lab/saves.tar.gz"
    fi
}

case "$type" in
overwatch)
    export HOME=$state/home WINEPREFIX=$state/prefix WINE_SIMULATE_WRITECOPY=1 WINEDEBUG=-all
    export FEX_ROOTFS=/data/rootfs FEX_THUNKHOSTLIBS=/data/fex/lib/aarch64-linux-gnu/fex-emu/HostThunks
    export FEX_THUNKGUESTLIBS=/data/fex/share/fex-emu/GuestThunks FEX_THUNKCONFIG=$state/fex/Config.json
    export FEX_APP_CONFIG_LOCATION=$state/fex/ FEX_APP_DATA_LOCATION=$state/fexdata/
    export FEX_APP_CACHE_LOCATION=$state/fexcache/ FEX_DISKCACHE=0 FEX_DISKCACHEANONCACHING=0
    export FEX_TSOENABLED=1 FEX_VECTORTSOENABLED=1
    export PATH=/data/fexbin:/data/fex/bin:/data/wine/bin:$PATH WINE=/data/wine/bin/wine
    mkdir -p "$state/fex" "$state/fexdata/Server" "$state/fexdata/Telemetry" "$state/fexcache"
    cp /data/fex/share/fex-emu/ThunksDB.json "$state/fex/"
    cp /data/fex/share/fex-emu/ThunksDB.json "$state/fexdata/"
    echo '{"ThunksDB":{"Vulkan":1}}' >"$state/fex/Config.json"
    WINEDLLOVERRIDES="mscoree,mshtml=" timeout 100 /data/fexbin/FEX "$WINE" wineboot -i >boot.log 2>&1
    # Wine writes its registry files later. Its folders exist already.
    test -d "$WINEPREFIX/drive_c/windows/system32"
    cp --remove-destination /data/dxvk/d3d11.dll /data/dxvk/dxgi.dll "$WINEPREFIX/drive_c/windows/system32/"
    folder="$WINEPREFIX/drive_c/Program Files (x86)/Overwatch"
    ln -s /data/game "$folder"
    restore
    export WINEDLLOVERRIDES="dxgi,d3d11=n,b;mscoree,mshtml=" DXVK_LOG_LEVEL=info DXVK_LOG_PATH=$state
    export DXVK_CONFIG="dxgi.forceRefreshRate = 60; dxgi.maxFrameRate = 60"
    cd "$folder/_retail_"
    WINEDEBUG=-all,err+module /data/fexbin/FEX "$WINE" Overwatch.exe >"$lab/program.log" 2>&1 &
    game=$!
    cd "$lab"
    finish() {
        # Ask first. Then stop Wine itself, which also writes its registry.
        timeout 5 /data/fexbin/FEX "$WINE" taskkill /im Overwatch.exe >/dev/null 2>&1 || true
        for _ in {1..40}; do kill -0 "$game" 2>/dev/null || break; sleep .1; done
        timeout 10 /data/fexbin/FEX "${WINE%/*}/wineserver" -k >/dev/null 2>&1 || true
    }
    ;;
minecraft)
    # The launcher refuses to run as root. Use the files' own owner.
    owner=$(stat -c %u /data/launcher/assets)
    [[ "$owner" != 0 ]]
    chmod 711 "$lab"
    chmod 666 /dev/dri/renderD*
    # These runtime files hold no saves or sign-ins.
    chmod -R a+rX /usr/share/fonts /etc/fonts audio opengl present ./*.so* ./*.json
    folder=/data/launcher/instances/$instance
    mkdir -p "$folder/minecraft"
    cat >/data/launcher/prismlauncher.cfg <<EOF
[General]
ApplicationTheme=system
AutomaticJavaDownload=false
AutomaticJavaSwitch=false
ConfigVersion=1.3
IconTheme=flat
IgnoreJavaCompatibility=false
IgnoreJavaWizard=true
JavaPath=/data/java/bin/java
LastHostname=$(hostname)
Language=en_US
MaxMemAlloc=5120
MinMemAlloc=1024
SelectedInstance=$instance
UserAskedAboutAutomaticJavaDownload=true
EOF
    cat >"$folder/instance.cfg" <<EOF
[General]
ConfigVersion=1.3
InstanceType=OneSix
JavaPath=/data/java/bin/java
MinecraftWinHeight=1080
MinecraftWinWidth=1920
OverrideJavaLocation=true
OverrideWindow=true
name=Minecraft
EOF
    if [[ ! -e "$folder/minecraft/options.txt" ]]; then
        printf '%s\n' enableVsync:false maxFps:120 pauseOnLostFocus:false >"$folder/minecraft/options.txt"
    fi
    restore
    chown -R "$owner:$owner" "$state" /data/launcher/instances
    chown "$owner:$owner" /data/launcher /data/launcher/*
    as=(setpriv "--reuid=$owner" "--regid=$owner" --clear-groups env HOME="$state/home" USER=player
        XDG_RUNTIME_DIR="$state/run")
    chmod 700 "$state/run"
    LD_LIBRARY_PATH=/data/desktop/usr/lib/aarch64-linux-gnu:/data/libraries XDG_DATA_DIRS=/data/desktop/usr/share \
        "${as[@]}" /data/desktop/usr/bin/openbox --config-file "$lab/openbox.xml" >openbox.log 2>&1 &
    LD_LIBRARY_PATH=$lab/audio:$lab:$lab/opengl PATH=/data/java/bin:$PATH \
        "${as[@]}" /data/prism/PrismLauncher -d /data/launcher -l "$instance" >"$lab/program.log" 2>&1 &
    game=$!
    finish() {
        # Java's own shutdown hook stops the world and writes it.
        pkill -TERM -x java || true
        for _ in {1..150}; do pgrep -x java >/dev/null || break; sleep .1; done
    }
    ;;
*) exit 1 ;;
esac

export VIRTAX_GAMECAST=1
LD_LIBRARY_PATH=$libraries PATH=$lab/audio:$PATH "$lab/relay" --composite &
relay=$!
(
    # Report the first real picture, so Play does not open on a black screen.
    set +o pipefail
    while ! [[ -e closing ]]; do
        drawn=$(LD_LIBRARY_PATH=$lab ./xwd -root -silent 2>/dev/null | tail -c +4096 | tr -d '\0' | head -c 200001 | wc -c)
        if (( drawn > 200000 )); then touch drawn; break; fi
        sleep .5
    done
) &
(
    until [[ -e closing ]]; do sleep .2; done
    finish
    sync
    touch closed
    exec sleep infinity
) &
closer=$!
status=0
wait -n -p ended "$audio" "$relay" "$game" || status=$?
if [[ -e closing ]]; then wait "$closer"; fi
if [[ "$ended" == "$game" ]]; then echo "Title exit status $status" >>program.log; fi
exit 1
