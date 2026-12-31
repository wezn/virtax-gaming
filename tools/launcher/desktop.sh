#!/usr/bin/env bash
# Run inside one transient systemd user unit. Its cgroup owns the whole desktop.
set -euo pipefail
umask 077
cd -P "$(dirname "$0")/../.."
root=$PWD
play="/run/user/$(id -u)/virtax-play"
[[ "$RUNTIME_DIRECTORY" == "$play" && -d $play && -O $play ]]
case "$3" in 1600x900|1920x1080|2560x1440|3840x2160) ;; *) exit 2;; esac
mkdir -p .build "$play/run" "$play/home"
exec 9>.build/gamecast-display.lock
flock -n 9 || exit 1
if [[ -e /tmp/.X94-lock || -e /tmp/.X11-unix/X94 ]]; then
    echo "Game display :94 is in use" >&2
    exit 1
fi
export DISPLAY=:94 XAUTHORITY="$play/auth" XDG_RUNTIME_DIR="$play/run"
export PULSE_SERVER="unix:$play/run/pulse-lab" PULSE_SINK=lab PULSE_SOURCE=lab.monitor
unset WAYLAND_DISPLAY SESSION_MANAGER DBUS_SESSION_BUS_ADDRESS XDG_SESSION_ID
unset XDG_DATA_HOME XDG_CONFIG_HOME XDG_CACHE_HOME XDG_STATE_HOME
touch "$XAUTHORITY"
xauth -f "$XAUTHORITY" add :94 . "$(mcookie)"
Xvfb :94 -screen 0 "$3x24" -auth "$XAUTHORITY" -nolisten tcp -noreset &
xpid=$!
deps=$root/.build/stream-lab/sys
pulse=()
if [[ -x $deps/usr/bin/pulseaudio ]]; then
    paths=("$deps"/usr/lib/pulse-*/modules)
    modules=${paths[0]}
    multiarch="$deps/usr/lib/$(uname -m)-linux-gnu"
    export PATH="$deps/usr/bin:$PATH"
    export LD_LIBRARY_PATH="$modules:$multiarch:$multiarch/pulseaudio"
    pulse=("--dl-search-path=$modules")
fi
HOME="$play/home" pulseaudio -n --daemonize=no --exit-idle-time=-1 "${pulse[@]}" \
    --load="module-null-sink sink_name=lab rate=48000 channels=2" \
    --load="module-native-protocol-unix socket=$play/run/pulse-lab" &
ppid=$!
for _ in {1..100}; do
    kill -0 "$xpid" "$ppid"
    if xdpyinfo >/dev/null 2>&1 && pactl info >/dev/null 2>&1; then break; fi
    sleep .1
done
xdpyinfo >/dev/null
pactl info >/dev/null
xsetroot -solid '#0e121a' -cursor_name left_ptr
wm="$HOME/.local/share/virtax-gaming/runtime/desktop/usr"
if [[ ! -x "$wm/bin/openbox" ]]; then wm=/usr; fi
HOME="$play/home" LD_LIBRARY_PATH="$wm/lib/$(uname -m)-linux-gnu" \
    XDG_DATA_DIRS="$wm/share:/usr/share" "$wm/bin/openbox" --config-file "$root/tools/launcher/openbox.xml" &
wmpid=$!
dbus-run-session -- "$root/.venv/bin/python" -m tools.launcher.session "$1" "$2" "$xpid" "$4" &
owner=$!
wait -n "$xpid" "$ppid" "$wmpid" "$owner"
