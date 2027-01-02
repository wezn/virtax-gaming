# Personal game library

Bookmark one page for the games you run on your own Linux computer. Open a
launcher, pick a game, or resume the desktop you left running. Click a heart
to save a favorite and use the gear to adjust the stream.

Press **/** or **Ctrl+K** (**⌘K** on Mac) to search by title or launcher.
**Enter** opens a unique exact title or the only match. For several matches,
**↓** focuses the first result. **Esc** clears the search. Search includes
games beyond **Show more games**. A paused VM opens with **Resume** focused
so you can press **Enter** to continue. On a focused card use the arrows
to move across or down the grid, and **Home** or **End** to reach the first
or last displayed game.

**While playing**, use **Ctrl+Shift+L** to focus **Library**, including in
fullscreen. Press **Enter** to return to the library, **Tab** to reach the
other toolbar buttons, or **Ctrl+Shift+L** again to refocus the game. Release
a locked mouse with **Esc** first. On a phone, tap the handle at the top of
the fullscreen game to reveal the toolbar.

**With a standard controller**, use the bumpers to change tabs. The D-pad
or left stick follows the grid. The bottom face button selects, the right
one goes back, the left one toggles a card's favorite and the top one opens
settings. Use left and right to change a focused menu value. Controller play
is supported in the two [built-in VM games](VM-GAMES.md#a-two-minute-tour).
The controller won't start host programs or select an action that discards
a game.

**[VM games](VM-GAMES.md)** lets you preload games in separate Virtax machines.
Return to the library to pause one, switch games or move play to another
screen. Ending a VM discards unsaved progress. Invited players can keep
[Slipstream saves](ACCOUNTS.md#save-a-slipstream-flight) when enabled.
You can also run `./ptm vm-games`
on a prepared GPU host for a temporary library with only the two sample games.

**On a host desktop**, **Library** leaves your game running, even when you close the tab. **Resume**
reconnects to it. **End session** closes the whole desktop, including open
games and launchers. Save in the game first. A host reboot ends a session but
keeps the library, profiles and sign-ins that the launchers saved on disk.

The player accepts one viewer at a time. Click inside the stream to type or use
the menus. The keyboard icon opens the layout menu and touch controls. Use a
browser with WebCodecs and AV1 or H.264 decoding over HTTPS or localhost.

### Return to a game

On **Home**, the session at the top shows which screen has control. For a
host desktop already in use, choose **Library** on that screen first and
**Refresh** on this one. For a VM choose **Move here**, then confirm. Cancel
leaves the other screen connected. An old confirmation cannot take over a
newer connection. If another screen resumes while an **End session** or
**Switch** request is pending, the library asks you to check the game
again. This also protects progress if that screen has already paused.

**Library** also works while a game is opening. A request already accepted
by the host can finish in the background. Check the game status before
starting another copy. Choose **Resume** to reconnect to a running desktop.
Switching away from a host desktop closes every game and launcher on it.
You will be asked to confirm. Save your work in each game first.

### Mouse controls

Click in the game to aim with the mouse free. Choose **Lock mouse** for
continuous turns that can go past the edge of the screen. Both use your
system's pointer speed, so the sensitivity stays the same when you switch.

With **Automatic**, the lock follows the game. Opening an inventory, chat or
pause menu frees the mouse, and closing it locks the mouse again. **Esc** goes
to the game, so one press closes a menu or opens the pause menu. After **Esc**,
the browser may wait for a click or key press before it locks again. You can
keep aiming with the free mouse until then. Choose **Lock mouse** again to stop.

In the other two modes, **Esc** only releases the pointer and the camera stays
still until you click the game. Use the toolbar's **Esc** to send the key.
Browsers with keyboard lock also send **Esc** to the game in fullscreen. Hold
it to exit.

Windows games in a VM switch the same way once the
[Windows runtime](../../tools/windows/README.md#vector-range-inside-a-virtax-vulkan-vm)
is rebuilt with this version's relay. An older runtime still plays, with the
free mouse pointing at menus. Vector Range has no menus, so it stays locked
until **Esc**.

The **player gear → Unlocked mouse** setting applies until you leave the player.

- **Automatic** points at menus and switches to small movements for aiming
  when the game hides the system cursor.
- **Menu cursor** keeps clicks aligned in games that draw their own pointer.
- **Free aim** sends only movement after you click, even if the system cursor
  stays visible. Switch back to **Automatic** for launchers.

### Which settings change

- The **library gear** saves browser defaults. Resolution applies to a new
  host desktop. A VM has a fixed display size.
- The **gear on a VM game card** lets you choose that game's frame rate and
  quality before playing. Clear **Use browser frame rate and quality** to
  customize the two controls. Check it and choose **Save for this game** to
  return to browser defaults without changing any other game.
- The **player gear** applies live changes. Video settings for a VM are
  remembered for that game. A mouse change lasts for the current player.

Closing a dialog without saving leaves your settings unchanged. Old browser
preferences use the same keys. If the browser blocks storage, changes last
until you reload the tab. Saving video settings while the host is missing
keyboard layouts preserves your previous layout.

### Stream quality

Use the **library gear** to set the resolution before launching. The
**player gear** changes frame rate and quality while the game stays open.
A running desktop keeps its resolution. Most video changes take effect on
the same connection. Entering a faster AV1 mode from an ordinary stream
briefly reconnects the viewer to the same game. Preferences are saved
separately for each browser and address. The player also remembers video
preferences for each VM title. Its monitor size is fixed.

| Goal | Suggested settings | Video target |
| --- | --- | --- |
| Fewer artifacts during movement | 1080p, 60 fps, High | 32 Mbps |
| More detail on a large screen | 1440p, 60 fps, High | 52 Mbps |
| Smoother aiming on a fast display | 1080p, 120 fps, High | 48 Mbps |
| Sharp menus and text | 4K, 30 fps, High | 52 Mbps |
| Fine detail on a 120 Hz display | 1440p, 120 fps · AV1, Balanced | 48 Mbps |
| Fine detail in motion on a 4K display | 4K, 60 fps · AV1, Balanced | 56 Mbps |
| A slower connection | 900p, 30 fps, Economy | 5 Mbps |

The default is 1080p at 60 fps on Balanced (18 Mbps). **1440p120 and
4K60 are optional on host desktops.** Select the resolution first, then
the frame rate marked **AV1**. Try Balanced with at least 61 or 71 Mbps
available respectively, a fast AV1 decoder and a display that can show
the chosen rate. See [the device and mode results](FAST-DESKTOP.md) for
measured limits. Both modes use SDR. A 10-bit decoder alone cannot enable HDR.

Set the game to fullscreen at the desktop resolution and use the player's
fullscreen button. A game that draws fewer pixels or runs slowly cannot
deliver the extra detail or motion. Check **Stream performance** for the
decoded size and any upscaling. A browser can accept a codec and still run
too slowly. If decoding or drawing falls behind, the player can drop to
1440p60 or 4K30. Use **Restore my settings** to retry after conditions improve.

Host desktops also offer 90 and 120 fps at 900p and 1080p with AV1.
Desktop H.264 supports up to 60 fps through 1440p and 30 fps at 4K.
The VM player supports 90 and 120 fps on compatible H.264 decoders.
Slipstream sends those two H.264 rates at 720p.

For games on the host desktop, turn VSync off and set the game's own limit
to about twice the stream's frame rate if it can hold that, such as 120 or
144 fps for a 60 fps stream. A game limited to about 60 fps drifts against
the 60 fps screen capture, so some pictures repeat and others are skipped.
See [the measurements](MEASUREMENTS.md#game-frame-rate-on-the-host-desktop).

The menu estimates the bandwidth needed for video peaks and audio. Allow
extra headroom for other traffic. On wide screens the toolbar shows received
video bitrate, codec and frame rate. A still scene may use very little data.
Open **Stream performance** for frame timing and the option to keep a
small live readout on screen. If playback falls behind, the stream can
reduce quality and then picture size. Your saved choice stays intact.
It also tries to restore that choice when bandwidth returns.

If a fast AV1 encoder cannot start, the host first retries at its ordinary
hardware rate. After two failed starts, it tries CPU H.264 at 30 fps.
The player displays **H.264 CPU** and you can apply the settings again to
retry the GPU. During CPU recovery a 4K desktop streams at 1080p and the
game keeps its original resolution. The CPU fallback requires FFmpeg with `libx264`.

### Keyboard layouts

**Automatic** matches the browser's keyboard map to the layouts installed on
the host. If the browser doesn't provide a map, the player uses individual key
presses to recognize the layout while the mouse is free. Matching happens in
the browser. The stream carries physical key events and the chosen layout ID.

- Choose **Stream settings → Keyboard layout** before playing, or open the
  **keyboard icon → Layout** in the player to switch immediately. The player
  remembers your choice in this browser for this address. The localhost and
  HTTPS bookmarks have separate preferences.
- Choose an explicit layout if Automatic gets a symbol wrong or two layouts
  share the same letters. Options include French and Belgian AZERTY, German
  and Swiss QWERTZ, Dvorak, Colemak, Workman and BÉPO.
- The touch keyboard shows the current layout. Tap **Shift** or **AltGr** to
  toggle that layer. The **@** shortcut uses the combination for the selected
  layout where available.
- Only the private game desktop changes. Games using physical key positions
  keep the same movement keys. On French AZERTY the usual WASD positions read
  ZQSD. For a game that expects US key names, select **US · QWERTY** or
  change the bindings in the game.

### Sign in to Minecraft

In Minecraft or Prism Launcher, choose **Add Microsoft account**. Keep Prism
open and use the Microsoft account you use for Minecraft: Java Edition.

- **Inside the stream**, click the white **Sign in with Microsoft** button.
  If the host has enabled Firefox, sign in there. If you approve the
  permissions, choose **Open Prism Launcher** when Firefox asks. Once the
  account appears in Prism you can close Firefox. Otherwise, use
  **Open Microsoft** in the player prompt.
- **On your own device**, scan the live QR code or use **Sign in** in the
  player toolbar. Enter the current code on
  [Microsoft's website](https://www.microsoft.com/link), then return to
  the game tab.

If the code expired or the session ended, start sign-in again. Keep the
code and QR image private.

## Host setup

Run this from a source checkout with `uv sync --frozen` completed. You need
a Linux user session with systemd, Xvfb, xauth, x11-utils, x11-xserver-utils,
Openbox, dbus-run-session, PulseAudio and its command-line tools, libXtst,
libXfixes for automatic mouse detection, and FFmpeg with the NVIDIA
`av1_nvenc` and `h264_nvenc` encoders. The server creates a separate
display and audio sink only when you play. Display `:94` is shared with the
[Gamecast lab](../../tools/windows/README.md), so use one of them at a time.

For keyboard layouts, install `setxkbmap`, the XKB data and libxkbcommon
(`x11-xkb-utils`, `xkb-data` and `libxkbcommon0` on Ubuntu). Without them,
the player offers the default US keyboard. The host's
[layout list](../../tools/launcher/keyboard.py) defines the permitted XKB
layout and variant pairs. The browser cannot send custom XKB definitions.

This feature runs trusted applications under your own Linux account. The
private display keeps input and video separate from your usual desktop.
It does **not** isolate applications from files accessible to your account.
Keep this launcher private. For a link to send to other people use the
[playtest studio](../../README.md#give-chat-a-playable-snapshot).

Create `~/.config/virtax-gaming/library.json`. Start with a game installed
on the host. This example uses GNOME Sudoku, available as `gnome-sudoku`
on Ubuntu.

```json
{
  "computer": "My PC",
  "apps": [
    {
      "id": "sudoku",
      "name": "Sudoku",
      "command": ["/usr/games/gnome-sudoku"]
    }
  ]
}
```

Run `.venv/bin/python -m tools.launcher` in the checkout. Open the private
link in `~/.local/state/virtax-gaming/launcher/link`. Keep the whole link
secret. If the host is remote you can forward port 7928 over SSH, for example
with `ssh -N -L 7928:127.0.0.1:7928 user@host`.

The library can also start without a catalog. **Add your first game** explains
both ways to play. Open **Library → Setup guide** to revisit the instructions.
Choose **Local game**, **Steam** or **Prism** for an example. **Copy JSON**
copies the displayed template only. If copying is unavailable, the text is
selected for you. Adjust the example paths on the host and merge the entries
into your existing catalog. Use **Refresh library** after saving. For Steam
or Prism, choose **Find games** to start the review. When adding or removing
VMs, restart the launcher when idle to load the new VM list.

**Needs setup** opens a specific repair step. After fixing the host, use
**Refresh library** to check again. Opening the page only checks for local
files, tools and devices. It never runs a discovered program, starts a VM or
tests the encoder. A session that is already running can still be resumed.
If the catalog or saved library is unreadable, back it up before repair.
Opening the library won't reset it.

### Add a launcher or game

Append an object to `apps`, then reload the library. Use a unique lowercase
ID, a display name and the absolute path of an executable. Supply each
argument as a separate string. For a launcher, set `kind` to `launcher`.
The web client can select these IDs but cannot supply a shell command.

```json
{
  "id": "prism",
  "name": "Prism Launcher",
  "kind": "launcher",
  "profile": "minecraft",
  "via": "Minecraft Java Edition",
  "command": ["/usr/bin/prismlauncher"]
}
```

- **Profiles.** Each app gets a persistent home under
  `~/.local/share/virtax-gaming/profiles/<profile>`. The profile defaults to
  the app ID. Use the same profile for a launcher and its games.
- **Steam.** Give the Steam launcher the ID `steam`. In **Library → Add game**,
  enter a title and the numeric App ID from the Steam store URL. The launcher
  appends `-applaunch` and that ID to the Steam command. Removing the shortcut
  keeps the installed files. To find installed games automatically, set the
  top-level `steamapps` field to the absolute directory containing
  `appmanifest_*.acf`.
- **Prism.** Set the top-level `instances` field to Prism's absolute instances
  directory. Each instance with an `instance.cfg` becomes a shortcut. To
  make one the main Minecraft card, add a game with the ID `minecraft` using
  the same profile and set `default_instance` to the instance directory name.
  Install `curl` on the host for the in-stream sign-in prompt. The toolbar
  link and QR code work independently.
- **Other launchers.** Use their regular executable or a trusted local script
  that prepares the runtime. Keep the script running until the app exits.
  For a second command in the same session, set `action` to its argument list
  and `action_name` to its toolbar label. Set `auto_action` to `true` to start
  it alongside the launcher. An optional `on_stop` absolute executable path
  runs as the unit's stop hook.
- **Artwork.** Use JPG, PNG, WebP or SVG files you have permission to display.
  Copy them into `~/.local/share/virtax-gaming/art` and set `icon`, `cover` or
  `hero` to the filenames. A wide `hero` puts the game in the featured carousel.
  Only named images are sent to the signed-in or linked browser. Use regular
  files in a real directory. Symbolic links, hard links and compressed copies
  alongside the named image are ignored. Slow or missing covers get built-in
  artwork. After repairing a file, reopen **Library** to retry failed images.

### Preview games before adding them

To choose which installed titles appear, put either or both approved directories
under `discovery` in `library.json`. Keep the corresponding trusted `steam` or
`prism` launcher in `apps`. These example directories are on the host.

```json
{
  "apps": [
    {"id": "steam", "name": "Steam", "kind": "launcher", "command": ["/usr/bin/steam"]},
    {"id": "prism", "name": "Prism", "kind": "launcher", "command": ["/usr/bin/prismlauncher"]}
  ],
  "discovery": {
    "steamapps": "/srv/games/steamapps",
    "instances": "/srv/games/prism/instances"
  }
}
```

Reload, then choose **Library → Find games**. Review the names and select up to
ten per batch. **Add selected** creates shortcuts. The latest batch appears
first with a **Just added** label until you leave the Library tab. Select
a game separately to play it.

Use **↑** and **↓** on a keyboard or D-pad to browse the list. Select a
game with **Space** or the bottom face button. Press **→** to focus
**Add selected**, then confirm. Press **←** to focus **Check again**.
The filter keeps selected games visible so you can review the whole batch.

If a selection changes during review, choose **Check again**. Removing a shortcut
leaves installed files alone. A missing installation keeps its approved name and
favorite for when it returns.

The existing **top-level** `steamapps` and `instances` fields still add games
automatically. To review a directory, put it only under `discovery`. Existing
host entries and Steam shortcut names take priority. The private preview lists
titles and IDs, never folders, executable paths, command lines or manifest contents.
It reads Steam `appmanifest_*.acf` and Prism `instance.cfg` names in the approved
folders, skips links and builds argument lists from trusted launcher settings.
Use only installations and game profiles you trust.

### Optional Firefox window for Prism

To open Microsoft's page directly in the game desktop, install a current
[Firefox build](https://support.mozilla.org/en-US/kb/manually-install-firefox-linux)
at `/opt/firefox/firefox` and make sure `flock` is available. For a different
installation, export `VIRTAX_PRISM_FIREFOX` with the absolute executable path
in the script that starts Prism. Enable it for the profile from the example.

```sh
config="$HOME/.local/share/virtax-gaming/profiles/minecraft/.config/virtax-gaming"
mkdir -p "$config"
touch "$config/use-firefox"
```

Prism builds that use `prismlauncher://oauth/microsoft` need a URI handler.
The launcher registers it in the temporary Firefox profile. For portable
builds, link the executable or wrapper that opens the same Prism data
directory, without a game selection. The wrapper must forward its arguments.

```sh
ln -s /absolute/path/to/prism-wrapper "$config/prism"
```

If the link is absent, the handler uses `prismlauncher` from the game
desktop's PATH. Without either executable the player offers device sign-in.
The temporary profile is removed when Firefox exits or the desktop stops.
Prism keeps its own account data. Remove `use-firefox` to use the player
prompt again.

## Run on startup

Stop the foreground process first. The [user service](../../tools/launcher/virtax-gaming.service)
uses `~/projects/virtax-gaming`. Adjust both paths in the unit if needed.

```sh
install -Dm600 tools/launcher/virtax-gaming.service ~/.config/systemd/user/virtax-gaming.service
systemctl --user daemon-reload
systemctl --user enable --now virtax-gaming.service
loginctl show-user "$USER" -p Linger
```

For a dedicated host, enabling user lingering with `loginctl enable-linger`
lets the service start at boot and run after log out. Restarting just
`virtax-gaming.service` preserves the game in the separate
`virtax-play.service`.

## Optional private HTTPS with Tailscale

Use a machine signed in to your personal tailnet. Create
`~/.config/virtax-gaming/owner.json` with the host's full DNS name, an
unused HTTPS port and the account login that should have access.

```json
{"host":"machine.example.ts.net:8445","login":"owner@example.com"}
```

```sh
systemctl --user restart virtax-gaming.service
sudo tailscale serve --bg --https=8445 "unix:$XDG_RUNTIME_DIR/virtax-gaming/serve.sock"
```

Open the corresponding HTTPS address on a device signed in as the configured
owner. [Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve)
forwards the identity to the private Unix socket. The loopback port always
requires the private link. Keep Funnel off. To remove this route, run
`sudo tailscale serve --https=8445 off` using the port you chose.

For friends with their own accounts, see [Invite-only player accounts](ACCOUNTS.md). It is off by default and separate from this owner flow.

## Troubleshooting

- **Can’t connect.** Check `systemctl --user status virtax-gaming`, the tailnet
  account or SSH tunnel, and the browser's WebCodecs support.
- **Game won’t open.** Check `journalctl --user -u virtax-play` and the private
  `launcher.log` and `game.log` in `~/.local/state/virtax-gaming/launcher`.
  Those logs can contain account details. Keep them private.
- **Stream stalls.** Try **Balanced** or **Economy** from the player gear.
  Lowering the frame rate also reduces decoding work. If necessary choose a
  lower resolution before starting a new session.
- **Access expired.** Reopen the entire bookmark from
  `~/.local/state/virtax-gaming/launcher/link`, including the part after
  `#`, or sign in to the approved account. Keep the bookmark private.
  To revoke it, stop the library, move the local link file aside and start
  the library to issue a new one.
- **Host took too long to respond.** Check the connection and that the launcher
  is running. Choose **Try again** or **Refresh library** to check the current
  session before launching anything else. Retrying reads the library without
  starting, moving or ending a game.
- **The host didn’t confirm a request.** The action may have finished even
  though the reply was lost. The library checks the host again without
  repeating a launch or stop. If the game is already open, choose **Resume**.
  For **Find games**, use **Check again** to repeat a scan without adding anything.

## Verify a checkout

For a native and Chromium comparison on a separate device, use the
[field trial kit](FIELD-TRIALS.md). It includes an offline test card.

See the [library comparison and recovery checks](LIBRARY-TESTS.md) for
before and after results, startup costs and the separate VM smoke test.

Run `.venv/bin/python -m tools.launcher.library_test` with Playwright Chromium and
FFmpeg with libaom for the offline library tests. No GPU or game is required.
Use `.venv/bin/python -m tools.launcher.library_measure --runs 9 --out .build/library`
to capture synthetic screenshots and per-run JSON. To compare an older checkout,
copy `tools/launcher/library_{fixture,measure}.py` there and run the same command
with the same interpreter from that directory. Add `--simulate-link` to apply
80 ms of latency and a 10 Mbps limit to each measured page in Chromium, or
`--layout-delay-ms 500` to delay the keyboard catalog response. The JSON reports
both decoded and transferred JavaScript body bytes. Headers are excluded.

The fixture uses a temporary catalog, simulated desktops and VMs, and a generated
AV1 test card. Times start at navigation and end when cards are present, the
player opens, and the test card is decoded. Each run uses a fresh browser context
after one warm-up per journey. The script counts individual key presses including
letters and a missed Enter. The scripts measure the local UI only. They exclude
user feedback and actual game startup.

Run the host-independent tests with
`.venv/bin/python -m pytest tests/test_launcher.py tests/test_gamecast.py`.
On an NVENC host with Playwright Chromium installed, run
`.venv/bin/python -m tools.launcher.browser_test` to exercise both video
codecs, bitrate and frame rate changes, stall recovery, mouse lock and release,
unlocked mouse modes, keyboard detection, layout switching, touch keys,
search, favorites, shortcuts and reconnect. It uses a temporary
library and a generated color field. It never captures your desktop or
starts your games.
