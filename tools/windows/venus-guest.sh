#!/bin/bash
# A temporary Virtax guest, always inside its own Xvfb.
set -euo pipefail
display=()
if [[ ${1:-} == --range-player ]]; then
    # The dedicated Range copy can start X and PulseAudio concurrently.
    # The builder and other games use the regular /opt/venus/run wrapper.
    [[ "$PWD" == /opt/venus && -e range-copy && -x armwine/bin/wine && ! -e portable ]]
    export DISPLAY=:1 XDG_RUNTIME_DIR=$PWD PATH=$PWD:$PATH LD_LIBRARY_PATH=$PWD
    export VK_DRIVER_FILES=$PWD/virtio_icd.json
    Xvfb :1 -screen 0 1920x1080x24 -nolisten tcp -noreset -extension GLX >x.log 2>&1 &
    display=("$!")
fi
[[ "$PWD" == /opt/venus && "$DISPLAY" == :1 && "$VK_DRIVER_FILES" == "$PWD/virtio_icd.json" ]]
lab=$PWD
export HOME=$lab/home XDG_RUNTIME_DIR=$lab/runtime WINEPREFIX=$lab/prefix
export PULSE_SERVER="unix:$lab/runtime/pulse-lab" PULSE_SINK=lab PULSE_SOURCE=lab.monitor
export PATH=$lab/build:$PATH
export BOX64_PATH=$lab/wine-11.0-staging-amd64-wow64/bin:/usr/bin BOX64_LD_LIBRARY_PATH=$lab/box64/x64lib
export BOX64_NOBANNER=1 BOX64_LOG=0 WINEDEBUG=-all WINEDLLOVERRIDES="mscoree,mshtml="
export WINE=$lab/wine-11.0-staging-amd64-wow64/bin/wine BOX64=$lab/build/box64
runner=(box64)
if [[ -d "$lab/armwine" ]]; then
    # This separate image is only ever built for the offline library range.
    test ! -e standalone && test ! -e portable || exit 1
    export WINE=$lab/armwine/bin/wine HODLL=libwow64fex.dll
    runner=()
fi
unset DBUS_SESSION_BUS_ADDRESS
if [[ ${1:-} == --init ]]; then
    status=0
    timeout -k 2 50 "${runner[@]}" "$WINE" wineboot -i >boot.log 2>&1 || status=$?
    if [[ $status == 137 ]]; then
        # The first Wine client can be terminated while the prefix is still
        # being initialized in another process. Wait for it and require a
        # successful second client before accepting the new prefix.
        echo "Initial Wine client terminated. Waiting for prefix initialization."
        timeout -k 2 30 "${runner[@]}" "${WINE%/*}/wineserver" -w >>boot.log 2>&1
        test -s "$WINEPREFIX/system.reg"
        timeout -k 2 25 "${runner[@]}" "$WINE" cmd.exe /c echo VIRTAX_READY >ready.log 2>&1
        grep -q '^VIRTAX_READY' ready.log
    elif [[ $status != 0 ]]; then
        tail -12 boot.log >&2
        exit "$status"
    fi
    exit 0
fi
# Keep diagnostics available to the worker if either stage of launch fails.
trap 'touch "$lab/failed"; exec sleep infinity' EXIT
if [[ -e range-copy ]]; then
    # A copy starts its own X server and audio service. Only the offline
    # builder's files are present, never the state of another player's VM.
    test -s "$WINEPREFIX/system.reg"
    test ! -e standalone
    mv runtime builder-runtime
    mkdir -m 700 "$XDG_RUNTIME_DIR"
else
    mkdir -m 700 "$HOME" "$XDG_RUNTIME_DIR"
    mkdir -p /etc/fonts /usr/share/fonts/truetype
    mv fonts/* /usr/share/fonts/truetype/
    echo '<fontconfig><dir>/usr/share/fonts</dir><cachedir>/var/cache/fontconfig</cachedir></fontconfig>' > /etc/fonts/fonts.conf
fi
export LD_LIBRARY_PATH=$lab/audio:$LD_LIBRARY_PATH PATH=$lab/audio:$PATH
sink="module-null-sink sink_name=lab rate=48000 channels=2"
if [[ -e range-copy ]]; then
    # The default null sink can sleep through a short hit after silence.
    # Keep small audio blocks even before the first recorder connects.
    sink+=" norewinds=yes"
fi
pulseaudio -n --daemonize=no --exit-idle-time=-1 --dl-search-path="$lab/audio" \
    --load="$sink" \
    --load="module-native-protocol-unix socket=$lab/runtime/pulse-lab" >pulse.log 2>&1 &
audio=$!
for _ in {1..500}; do
    kill -0 "$audio" || { cat pulse.log; exit 1; }
    if pactl info >/dev/null 2>&1; then break; fi
    sleep .01
done
pactl info >/dev/null || { tail -12 pulse.log; exit 1; }
if (( ${#display[@]} )); then
    for _ in {1..500}; do
        kill -0 "${display[0]}" || { tail -12 x.log; exit 1; }
        if xdpyinfo >/dev/null 2>&1; then break; fi
        sleep .01
    done
    xdpyinfo >/dev/null
fi
# Keep the same X server while the worker initializes the prefix. Wine's
# desktop process subscribes to raw mouse input on this display.
touch display-ready
until [[ -f initialized ]]; do sleep .1; done
cd game
export DXVK_LOG_LEVEL=info
native="dxgi,d3d11=n;$WINEDLLOVERRIDES"
if [[ -e "$lab/dxgi-memory-mib" ]]; then
    read -r size < "$lab/dxgi-memory-mib"
    [[ "$size" =~ ^[1-9][0-9]*$ ]]
    export DXVK_CONFIG="dxgi.maxDeviceMemory = $size; dxgi.maxSharedMemory = $size"
fi
if [[ -e "$lab/check-textures" ]]; then
    export VIRTAX_CHECK_TEXTURES=1
fi
if [[ -s "$lab/portable" ]]; then
    # Only this newly booted disk sees the host-selected game files. Test
    # its own GPU before starting the Windows program.
    test -e "$lab/range-copy"
    # The offline builder installed DXVK for Direct3D 8 to 11 and
    # vkd3d-proton for x64 Direct3D 12 in this prefix.
    test -e "$lab/dxvk/installed"
    export WINEDLLOVERRIDES="dxgi,d3d12,d3d12core,d3d11,d3d10core,d3d9,d3d8=n,b;$WINEDLLOVERRIDES"
    # Keep its pipeline cache out of the game's own folder.
    export VKD3D_SHADER_CACHE_PATH='C:\D3D12Shaders'
    # Vertical sync would freeze Direct3D games on this display. See present.c.
    export VK_DRIVER_FILES=$lab/present/icd.json
    # Wine's OpenGL reaches the GPU through Mesa's Zink and the same Vulkan
    # driver. Look for these libraries last. DXVK does not need them.
    export LD_LIBRARY_PATH=$LD_LIBRARY_PATH:$lab/opengl
    export __EGL_VENDOR_LIBRARY_FILENAMES=$lab/opengl/50_mesa.json
    export MESA_LOADER_DRIVER_OVERRIDE=zink GALLIUM_DRIVER=zink
    # Xvfb has no DRI3. Present through the Vulkan swapchain anyway, as DXVK
    # does. Mesa would otherwise pick a software path that shows no picture.
    export LIBGL_KOPPER_DRI2=1
    # In 32-bit programs DXVK discards idle pipeline libraries to save address
    # space, then stalls to build them again. Wine keeps them on its 64-bit
    # side, so discarding them would save nothing here.
    export DXVK_CONFIG="${DXVK_CONFIG:+$DXVK_CONFIG; }dxvk.trackPipelineLifetime = False"
    # It opens no window, so the program can load meanwhile.
    timeout -k 1 15 "$lab/present/gpu-check" >probe.log 2>&1 &
    check=$!
    cd "$lab/launch"
    program=$(cat "$lab/portable")
    test -f "./$program"
    if [[ -e "$lab/use-shaders" ]]; then
        export DXVK_LOG_LEVEL=debug DXVK_SHADER_CACHE=1 DXVK_SHADER_CACHE_PATH='C:\GameShaders'
    fi
    if [[ -e "$lab/build-shaders" ]]; then
        # Only the private, offline builder runs this branch. Its entire
        # disk, including any saves written on launch, will be discarded.
        box64 "$WINE" "./$program" >"$lab/program.log" 2>&1 &
        VIRTAX_BUILD_SHADERS=1 "$lab/relay" --game
        sleep 3
        # Ask the application to close its windows normally so DXVK can
        # flush the files. Skip caching if it needs input or never exits.
        timeout -k 1 6 box64 "$WINE" taskkill /im "$program" >"$lab/finish.log" 2>&1 || true
        timeout -k 1 10 box64 "${WINE%/*}/wineserver" -w >>"$lab/finish.log" 2>&1
        touch "$lab/game-shaders-ready"
        exec sleep infinity
    fi
    export VIRTAX_GAMECAST=1
    # Name a missing DLL or a wrong executable format in the private log.
    WINEDEBUG=-all,err+module box64 "$WINE" "./$program" >"$lab/program.log" 2>&1 &
    game=$!
    # Nobody can connect before the relay starts.
    wait "$check" || { cat "$lab/game/probe.log"; exit 1; }
    grep -F 'Found device: Virtio-GPU Venus (NVIDIA' "$lab/game/probe.log"
    "$lab/relay" --game &
    relay=$!
    status=0
    wait -n -p ended "$audio" "$relay" "$game" || status=$?
    if [[ $ended == "$game" ]]; then echo "Game exit status $status" >>"$lab/program.log"; fi
    exit 1
elif [[ -e "$lab/range-copy" ]]; then
    # The detached template already passed the separate D3D probe. The
    # player launch below checks the actual game's GPU and both shaders.
    test -e "$lab/initialized"
elif [[ -e "$lab/native" ]]; then
    # A launcher may install its game in another directory. Provide only
    # the x64 DLLs in this disposable prefix and leave SysWOW64 intact.
    test -e "$lab/standalone"
    windows="$WINEPREFIX/drive_c/windows"
    cp --remove-destination dxgi.dll d3d11.dll "$windows/system32/"
    export WINEDLLOVERRIDES="dxgi,d3d11=n,b;$WINEDLLOVERRIDES"
    # Verify a 32-bit launcher starting a 64-bit child. Keep the probe and
    # working directory away from game/ so local DLLs cannot mask a failure.
    probe="$WINEPREFIX/drive_c/VirtaxProbe"
    mkdir "$probe"
    cp d3d11.exe "$probe/check.exe"
    (cd "$lab/launch" && box64 "$WINE" 'C:\windows\syswow64\cmd.exe' /d /c 'C:\VirtaxProbe\check.exe') \
        >probe.log 2>&1 || { tail -30 probe.log; exit 1; }
    rm "$probe/check.exe"
    rmdir "$probe"
    echo "32-bit launcher started the x64 DXVK probe"
else
    WINEDLLOVERRIDES="$native" "${runner[@]}" "$WINE" d3d11.exe >probe.log 2>&1 || { tail -30 probe.log; exit 1; }
fi
unset VIRTAX_CHECK_TEXTURES
if [[ ! -e "$lab/range-copy" ]]; then
    grep -F 'Found device: Virtio-GPU Venus (NVIDIA' probe.log
    grep -F 'DXGI adapter MiB:' probe.log
    grep -F 'DXGI local budget MiB:' probe.log || true
    grep -F 'three 640x360 frames verified and presented' probe.log
    if [[ -e "$lab/check-textures" ]]; then
        grep -F 'D3D11 textures verified:' probe.log
    fi
fi
if [[ -e "$lab/standalone" ]]; then
    cd "$lab/launch"
    shopt -s nullglob nocaseglob
    executables=(*.exe)
    [[ ${#executables[@]} == 1 ]]
    # Keep serving when an installer hands off to another Windows process.
    # Its output stays inside the disposable guest.
    "$lab/relay" --composite &
    relay=$!
    box64 "$WINE" "./${executables[0]}" >program.log 2>&1 &
    wait -n "$audio" "$relay"
    exit 1
fi
export WINEDLLOVERRIDES="$native"
if [[ -e "$lab/prepare-range" || -e "$lab/range-copy" ]]; then
    export DXVK_SHADER_CACHE=1 DXVK_SHADER_CACHE_PATH='C:\VirtaxShaders'
    export VIRTAX_RANGE_SURFACE=1
    if [[ -s "$lab/effects" ]]; then
        # The host lists the backgrounds to prepare before Ready. A second
        # number asks a disposable test VM to report its pictures.
        read -r VIRTAX_EFFECTS review < "$lab/effects"
        [[ "$VIRTAX_EFFECTS" =~ ^[0-3]$ ]]
        export VIRTAX_EFFECTS
        if [[ -n "$review" ]]; then export VIRTAX_REVIEW=$review; fi
    fi
    shaders=$WINEPREFIX/drive_c/VirtaxShaders
    if [[ -e "$lab/prepare-range" ]]; then
        if [[ -d "$lab/dxvk" ]]; then
            # Imported games can be x64 or x86. Install both sets once, in
            # the clean template, so a player's private disk stays small.
            windows=$WINEPREFIX/drive_c/windows
            cp --remove-destination "$lab"/dxvk/x64/*.dll "$windows/system32/"
            cp --remove-destination "$lab"/dxvk/x32/*.dll "$windows/syswow64/"
            rm -r "$lab"/dxvk/x64 "$lab"/dxvk/x32
            # DirectDraw games paint their window with GDI, which an OpenGL
            # surface in the same window would cover. Draw them in software.
            "${runner[@]}" "$WINE" reg add 'HKCU\Software\Wine\Direct3D' /v renderer /d gdi /f >registry.log 2>&1
            mkdir "$WINEPREFIX/drive_c/D3D12Shaders"
            # Start these two only if something asks. Nothing is plugged in
            # while a VM runs. Keep winebus, which lists the mouse and keyboard.
            for service in PlugPlay Eventlog; do
                "${runner[@]}" "$WINE" reg add "HKLM\\System\\CurrentControlSet\\Services\\$service" \
                    /v Start /t REG_DWORD /d 3 /f >>registry.log 2>&1
            done
            touch "$lab/dxvk/installed"
        fi
        mkdir -m 700 "$shaders"
        VIRTAX_PREPARE=1 "${runner[@]}" "$WINE" aim.exe >builder.log 2>&1 || { tail -20 builder.log; exit 1; }
        grep -F 'Finished shader pass' builder.log
        grep -F 'Found device: Virtio-GPU Venus (NVIDIA' builder.log
        timeout 20 "${runner[@]}" "${WINE%/*}/wineserver" -w >flushed.log 2>&1
        test -s "$shaders"/*.dxvk.bin
        test -s "$shaders"/*.dxvk.lut
        sync
        touch "$lab/range-prepared"
        exec sleep infinity
    fi
    export DXVK_LOG_LEVEL=debug
    if [[ -d "$lab/armwine" ]]; then
        # The built-in game needs the desktop, D3D11 and PulseAudio.
        # Keep wineboot and Explorer, omit the background service manager.
        export WINEDLLOVERRIDES="services.exe=;$WINEDLLOVERRIDES"
    fi
fi
"${runner[@]}" "$WINE" aim.exe >aim.log 2>&1 &
game=$!
for _ in {1..2500}; do
    kill -0 "$game" || { tail -30 aim.log; exit 1; }
    if grep -q '^Ready' aim.log; then break; fi
    sleep .01
done
grep -F 'Found device: Virtio-GPU Venus (NVIDIA' aim.log
grep '^Ready' aim.log
if [[ -e "$lab/range-copy" ]]; then
    grep -F 'Shader cache hit: vs.' aim.log
    grep -F 'Shader cache hit: fs.' aim.log
    # Only this offline player copy can opt into the VMM video socket.
    export VIRTAX_GAMECAST=1
fi
"$lab/relay" &
wait -n "$audio" "$game" "$!" "${display[@]}"
