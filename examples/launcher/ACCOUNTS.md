# Invite-only player accounts

Friends can play games from this host with their own accounts. Each friend
signs in once on a trusted device and then comes back without the owner's
bookmark and without borrowing anyone else's login.

Player accounts are **off by default**. The owner's private bookmark and the
optional [Tailscale owner flow](README.md#optional-private-https-with-tailscale)
work as before and are never used for players. Players use their own server,
their own cookies and their own sign-in. Nothing in this guide opens public
ingress, changes DNS or turns on a cloud service. If you want any of that,
set it up yourself.

See the [two-player operator guide](PRIVATE-TRIAL.md) for separate invitations,
access deadlines, VM quotas and lost devices. The
[acceptance report](PLAYER-ACCEPTANCE.md) covers concurrent play and recovery
on a test host. Check the [provider matrix](PLAYER-PROVIDERS.md) before
choosing a game.

## What players get

- Only the games you grant them, and only games that run in a disposable
  Virtax VM. Host desktop apps, launchers such as Steam or Prism, commands,
  discovery, shortcuts, imports and settings stay with the owner.
- A private library instance per player: their own VM units
  (`virtax-player-<id>-<game>`), favorites, recent games and streams.
  One player can't see, claim, stream, transfer or end another player's
  game.
- Sign-in through an OpenID Connect provider you choose, using the
  authorization code flow with PKCE (Authlib). Players are identified by
  the provider's issuer and subject plus a stable internal ID with the
  explicit role `player`. Usernames and emails are never used as identity.

If the host changes a grant, an open library refreshes on the next
successful status check. A background tab checks when it becomes visible.
A withdrawn favorite and saved flight disappear until that game is
shared again. Rebuilding the library closes your viewer. Choose **Resume**
for a game you still have. Withdrawing a game ends its VM, so save before
asking the host to change the list. If no shared games are available,
ask the host to check the grant and game setup, then use **Refresh library**.

## Turn it on

1. Register a confidential or public OIDC client with your provider. Use the
   redirect URI `https://<your origin>/account/callback`. Store any client
   secret in a file readable only by you (`chmod 600`).
   Use a provider that supports fresh authentication and account selection
   as defined in [OpenID Connect Core](https://openid.net/specs/openid-connect-core-1_0.html#AuthRequest).
   Keep the provider and host clocks synchronized.
2. Create `~/.config/virtax-gaming/accounts.json`:

   ```json
   {
     "enabled": true,
     "origin": "https://games.example.org",
     "provider": {
       "issuer": "https://login.example.org",
       "client_id": "virtax-gaming",
       "client_secret_file": "/home/you/.config/virtax-gaming/oidc-secret"
     },
     "listen": {"certificate": "/path/fullchain.pem", "key": "/path/key.pem", "port": 8446},
     "max_vms": 1,
     "yield_to_owner": true
   }
   ```

   `origin` must be HTTPS. Requests for any other host are refused. Use
   `"listen": {"socket": true}` instead of a certificate to serve on
   `$XDG_RUNTIME_DIR/virtax-gaming/players.sock` behind an HTTPS proxy you
   run. Keep that proxy separate from the owner's Tailscale Serve socket.
   `max_vms` caps all invited players' resident VMs together. To prevent a
   single account from filling the pool, set `max_vms_per_player` to an
   integer from 1 to 8. For example, a pool of two and a per-player limit
   of one leave room for a second person. Omit the per-player setting to
   keep only the pool limit. With `yield_to_owner`, the server refuses new
   starts while the owner is playing.

   Each preload and paused game occupies a place until released. Resuming
   a game uses its existing place. Opening another browser or restarting
   the player server does not reset the count. Limits apply to new starts
   and never evict an existing game. Choose the pool size from
   [repeated measurements of the expected workload](CAPACITY.md). Any
   shared Linux account limit configured on the VM services also applies.
3. Check the file with `python -m tools.launcher.players check`. This also
   works while `enabled` is `false`. It validates the settings, secret file,
   test CA and TLS files, then lists the games, VM limits and optional
   features. It never opens a listener, contacts the provider or creates
   the account database, and it omits addresses and secrets. It cannot tell
   whether the provider, proxy or port will work.
4. Start the server: `python -m tools.launcher.players serve`. It runs
   until stopped and refuses to start twice.

   With `listen.socket`, startup never replaces something already at the
   socket path. After a crash it removes only the socket it recorded in its
   own private lock file, and only if nothing is listening there. Earlier
   versions left the socket behind without a record, so the first start
   after an upgrade can refuse. Stop the old player server, check that no
   process uses `players.sock` and remove that one file. Never remove the
   owner's `serve.sock`.

To turn player accounts off, set `"enabled": false` or stop the server.
Stop the running server for this to take effect. Existing accounts stay in
`~/.local/share/virtax-gaming/accounts.sqlite3`. Revoke access before shutdown
to end active grants and release player services.

## Invite a friend

```sh
python -m tools.launcher.players invite --label Sam --game range --hours 24
```

In a private terminal this prints a link of the form
`https://<origin>/invite#<code>` once. Use `--output` with a new private
file for non-interactive use. Send it privately. Each invite

- works once, for the first new provider identity that accepts it
- expires after `--hours` (default 24 hours, at most 7 days)
- grants only the listed VM games and the `player` role
- is never a login. After it is used, the player signs in with their
  provider account. The code sits in the URL fragment, so it never reaches
  server logs, and the page removes it from the address bar.

If the link is incomplete, reopen the original. If you chose an account
that already belongs to a player, the invitation remains available. Open
it again and select your own new identity. Returning players can sign in
without an invitation.

Run `python -m tools.launcher.players --help` for the full command list.

| Command | Effect |
| --- | --- |
| `list` | players, their games and open invites |
| `cancel-invite <id>` | cancel an unused invite |
| `grant <player> --game ...` | replace the games a player may play |
| `sign-out <player>` | end the player's sessions on every device |
| `revoke <player>` | remove access, close live streams within seconds and release their VMs |

## Sessions and devices

On the sign-in page a player chooses **Remember this device** or a temporary
session.

An explicit sign-in asks the provider for fresh authentication with
`max_age=0`. Invitations and **Use another account** also ask the provider
to show an account chooser. The service checks the signed `auth_time`
against the start of this request, in whole seconds. It rejects missing
times, earlier logins, results more than two minutes old or times more
than a minute in the future. A valid remembered session returns directly
without a new provider prompt. Signing out during a pending account switch
cancels that switch. Virtax never signs anyone out of the provider itself.

| | Remembered | Temporary |
| --- | --- | --- |
| Idle expiry | 14 days | 2 hours |
| Absolute expiry | 30 days | 12 hours |
| Cookie | persistent | ends with the browser |

Sessions are random server-side records. The browser only holds a
`__Host-` cookie that is `Secure`, `HttpOnly` and `SameSite=Lax`.
The database stores only a SHA-256 digest of it. A daily rotation waits
for a successful page or API response. A failed first request, such as
an old bookmark, keeps the existing cookie usable. Concurrent requests
may present the previous cookie for one minute after rotation. Every
state-changing request needs the matching `Origin` plus a per-session CSRF
value, which the page keeps in memory only. Stream sockets need the same
origin and send that value as their first message. No durable credential is
ever put in a URL, a log, `localStorage` or `sessionStorage`.

The **Account** page (the person icon in the library) lists signed-in
devices. Each row shows a short ID, last use and when access will end if
the device stays idle. The ID matches the end of the device ID in the
operator's list. It stays tied to this sign-in across restarts and renewals.
Players can sign out of this device, remove a lost device or sign out
everywhere. Removing another device or signing out everywhere first asks
the provider to confirm it's them (`prompt=login`, `max_age=0`), and
confirmations older than 10 minutes don't count. A removed or expired session
closes its open streams within about a second.

Sign-out covers your account details immediately. If the connection
drops, the page checks the original session without repeating sign-out.
Choose **Check again** if needed. Keep the browser private until you
know the outcome. If you chose **Sign out everywhere** and the reply
was lost, verify other devices separately or ask the host to sign you
out everywhere. A completed sign-out always leaves this tab on the
sign-in page, even if a different player signed in while it was waiting.

The page checks the device list when you return. You can also choose
**Refresh devices** without leaving the pairing form. After an interrupted
removal the page checks the same device ID again without repeating the
removal. If that check fails too, refresh the list or ask the host to
verify it. If the device is still there, check the ID before trying again.

The server checks the device and current game grants again when a queued
command acquires the player lock or a VM slot, and before returning
library data. Removal while waiting stops the command. Renewing a valid
grant keeps its place. A guest that already accepted a reservation can
remain paused for another trusted screen. A save already committed to
disk also survives device removal.

Signing in as someone else in the same browser ends the previous session
and closes its streams. The library and device pages check their original
session even if a different player signs in before scripts finish loading.
Old tabs return to sign-in when notified, on the next protected request or
when brought back into focus. They do not automatically open the new
library. Anyone who can open a **new** page in an unlocked trusted profile
can still use its current session. Use separate browser or OS profiles.

If sign-out cannot be confirmed, keep the browser private and retry or
remove it from another trusted device. Sign-out ends Virtax access on
that device. The identity provider may keep its own session.

## Pair a desktop app

This optional extension requires the invite-only HTTPS player server. Set
`"native_pairing": true` in `accounts.json` and start the server when idle.
Use the experimental [desktop app](../../clients/native/INSTALL.md)
or a client that implements the [device flow](PLAYER-INTERFACES.md).
The separate owner bookmark accepts none of these credentials.

1. Accept your own invitation in a trusted browser. Open **Account**.
2. In the app, choose temporary use or a trusted device. Enter the eight
   letters shown by your own app under **Pair a desktop** in the browser.
   Codes expire in five minutes. **Never enter a code sent by someone else.**
3. Check that the account, access period and code match. If the host
   set an earlier deadline, review the local date and time shown. The
   desktop and browser have separate sign-in limits. Choose **Use
   another account** if necessary. Confirm with your provider if requested,
   then enter the code again. Choose **Pair this desktop** or **Deny access**.
4. Return to the desktop to finish pairing. If the confirmation was lost,
   check the app before trying again. The desktop appears under **Signed-in
   devices** once it collects the grant. Choose **Refresh devices** if needed.
   Remove a lost device here. Closing an app can leave a trusted device
   paired. If you approved an unfamiliar code, **Sign out everywhere**.
   This also cancels approvals that a desktop has yet to collect.

Authlib handles the OAuth device authorization grant and refresh rotation.
The app receives play access to your granted VM games and their saves. It
cannot approve other devices or manage accounts. The browser cookie and
the provider's credentials stay out of the app. If renewal fails, sign in
again and remove the abandoned entry. An expired or revoked grant stops
its stream even if the game is still running.

The server allows up to 12 active app grants per player, 64 outstanding
codes on the host and eight code checks or decisions per player per minute.
To bound stored replay records, a grant also ends after 10,000 renewals.
Turn off `native_pairing` and restart when idle to refuse all native access.
This does not erase grants. Remove devices before re-enabling if they
should stay signed out. The database adds separate tables and preserves
existing browser sessions. An older server cannot use the new tokens as
browser cookies.

## Save a Slipstream flight

This option is off by default. It applies only to invited players who
can already open the built-in Slipstream VM. Rebuild the guest with
`make -C examples/slipstream gamecast VIRTAX="$VIRTAX_SRC"`. In
`library.json`, keep `"virtax_slipstream": true` and add
`"virtax_slipstream_saves": true`. Restart the player server when idle.
An already running VM keeps its original capabilities until it ends.

1. Start a flight, fly through a gate and choose **Library**. **Resume**
   goes back to the same paused machine. This still occupies a VM slot.
2. Choose **Save flight**. Wait for the saved score. Saving again asks
   before replacing the slot. If saving fails, keep the VM paused and
   retry after checking storage. Closing a tab alone never writes a save.
   To free the VM as well, choose **Save and release** and confirm. The
   library reopens the saved flight and checks the current pause before
   closing the VM. This also clears **Keep ready** for that game.
3. **End session** discards that VM and any progress since the save.
   Choose **Load saved flight** to continue on a fresh copy. **Play**
   on the ordinary card starts at the opening, even with a save present.
   Loading never replaces a playing or paused VM. It uses the same
   capacity checks as Play.

If someone resumed the game during the save, the release is refused.
Check the score and VM state before trying again. A lost reply can mean
the operation already finished. Loading a flight requires a free VM slot.

The save holds only the game's simulation state. The account server keeps
two generations in the player's private `saves/` directory. Each record
uses 112 bytes before filesystem overhead. Up to 16 records and one
incomplete write fit per player. Each save is specific to the executable,
course and slot. Keep the previous game build for access to its saves.
No host or guest profiles, login data, disk images or video are exported.

If one record is damaged, the library offers the remaining verified copy.
Before a write, the service checks the other builds in the same directory.
A mismatched or damaged record there blocks the write. The temporary
`.next` file names the build and slot so a complete write can be checked
after an interruption. It never appears as a saved flight.
If storage is full, move obsolete builds' records to private backup
storage while the server is stopped. Keep both generations together.
Turning off the option hides saved flights and leaves their files intact.
The owner bookmark, temporary demo, Vector Range and imported titles
keep their existing behaviour.

## Recovery

- **Lost or stolen device**: on another signed-in device, open Account and
  remove it. If no other device is signed in, the owner runs
  `sign-out <player>`. The player then signs in again with their provider
  account. No new invite is needed.
- **Lost provider account**: revoke the player, then send a new invite to
  their new account. Favorites and progress inside player VMs don't carry
  over.
- **Player shouldn't have access any more**: `revoke <player>`. Revoked
  players cannot sign in, even with another invitation, while their
  revoked identity is retained. The server checks for leftover VMs on
  restart. Repeat the same revoke if a VM fails to close. See
  [recovery](PRIVATE-TRIAL.md#recovery) for unconfirmed shutdowns.
  [Permanent cleanup](PRIVATE-TRIAL.md#remove-a-test-player)
  also forgets that identity and allows a fresh enrollment.
- **Host restart or server restart**: remembered sessions survive. Temporary
  sessions survive a server restart but not a browser restart. A paused VM
  game resumes where the player left it, unless the VM itself was stopped.
- **Provider down**: players who are already signed in keep playing. New
  sign-ins and confirmations fail with a plain message until it returns.
- **Database damaged**: stop the server and preserve the database with
  its SQLite journal, WAL and shared-memory files if present. Keep the
  entire backup private. A new database signs everyone out. Protect the per-player
  folders in `~/.local/share/virtax-gaming/players/`. They can include
  saved flights. Restoring the matching private database backup preserves
  the ID binding. A new invitation does not transfer old saves.

## Store sign-ins

Player accounts never collect, share or store anyone's store passwords.
See the [provider support matrix](PLAYER-PROVIDERS.md) for the optional
offline Slipstream simulation. It retains only a synthetic account marker
and a boot count in a separate private directory.

- Players get only games that run in a disposable, offline Virtax VM. Those
  VMs start from a read-only image and throw away their changes, so a player
  is never signed in to a store, and no store session is retained for them.
- Store launchers (Steam, Prism/Minecraft and other desktop apps) stay
  owner-only on the host desktop. The owner's store sign-ins are never shown
  to players.
- If a store game is ever offered to players, it needs its own isolated VM
  profile per player, using the store's own sign-in in that VM. Stores may
  then prompt again when the provider session expires, after a password
  change or MFA challenge, when a device limit is reached, when the VM disk
  is reset, or when the store's licensing check needs it. That prompt is
  expected and must not be bypassed.

## Identity contract

See the [native pairing and save interfaces](PLAYER-INTERFACES.md) for the
opt-in viewer protocol and the boundary between saves and private profiles.

[`tools/launcher/identity.py`](../../tools/launcher/identity.py) defines one
contract that every layer checks:

- **Accounts and persistence**: each player has a stable internal ID
  (`u` plus 12 hex digits) with the explicit role `player`.
  `players/<id>/identity.json` (mode 600) holds only
  `{"player", "role", "games"}`. Provider issuers, subjects, names and
  emails stay in `accounts.sqlite3`.
- **Private library and saves**. The server checks the identity in the
  open directory on each shelf or save operation. A saved flight also
  requires a Slipstream grant. New shelves carry the internal player ID.
  Older shelves pick it up on the next edit. Their original owner cannot
  be inferred from an unmarked file alone. Never move shelves between
  accounts. A VM belongs in a library only when its `state.json` names
  the same player.
- **VM units**: a player's VM must use the unit
  `virtax-player-<id>-<game>`, started with `VIRTAX_PLAYER_ID=<id>` and
  never as a temporary test unit.
- **Native services**: `vm_service` refuses to start before opening a worker
  if `VIRTAX_PLAYER_ID` and its runtime directory don't match, or if a player
  directory has no ID. If isolation can't be confirmed, no VM runs. It
  records the ID in `state.json`.
- **Guests and the GPU worker** receive no identity. Player VMs start from
  shared, read-only builder images and shader caches that only builders that
  never took input can publish. Every player gets a new disk, so no
  progress, store session or profile crosses between players. The optional
  simulated launcher always uses a fresh guest without shared checkpoints
  or shader caches. It receives a synthetic marker independent of the
  identity provider and the player's internal ID.

## Audit of the owner launcher

The player server reuses the owner's launcher code, so each owner-side module
was checked for what a player could reach:

| Module | Owner behaviour | For players |
| --- | --- | --- |
| `server.py` | A bookmark token in the fragment, `Bearer` on APIs, the token as the first stream message, strict `Origin`, Tailscale headers trusted only on the owner's Unix socket | Each player library listens on loopback TCP with its own random token, so `trusted_owner` never applies. The player server sets `Host`, `Origin` and `Bearer` itself and forwards only `Content-Type` and `Accept`. It proxies only `library`, `status`, `keyboards`, `standby`, `start`, `save`, `stop`, `shelf`, art and streams. Claims, `moveFrom` transfers and `switchFrom` resumes only reach that player's own machines. |
| `library.py` | Host apps, commands, discovery, shortcuts, imports, art | `PlayerLibrary` keeps only granted VM games, strips commands and actions, hides discovery and shortcuts, refuses previews, and allows only favorite and played edits. Art is served only for games in that filtered library. |
| `session.py` | The single host desktop session and its X input | Replaced with `HostOnly`, which refuses every desktop start and control. |
| `standby.py` | Per-game VM units | Per-player units from the identity contract, with capacity and owner-yield checks before any unit starts. A VM owned by someone else is reported as unavailable. |
| `vm_service.py` | The VM lifecycle and the stream relay | Refuses a player VM outside its own unit and records the player. Capacity-trial markers and temporary-owner following never apply to players. |
| `launcher.js` | Reads the token from the fragment and keeps it in memory. It never stores it. | The private HTML includes a per-session check. The page sends it as `X-Virtax-CSRF` to `/account/session`, on API reads and writes, for art and as the first stream message. A 401 or stream close 4401 returns to sign-in. Only display preferences go to browser storage. |

### Library contract for flight saves

`/api/library` and `/api/status` include `standby.slipstream.progress`
only for the enabled account and a save-aware build. Use `phase` and
`session` for a live Resume. Use `canSave` and `canLoad` for the two
separate disk actions. The sole visible slot is 1. A saved or backup
record includes `hits`, `gates` and a random `revision`. An empty slot
has an empty revision. `incompatible` identifies a save from a different
game build. Damaged or unavailable storage disables both
actions when no good copy can be read.

- To save, POST `{sid, park, revision}` to `/api/save` with the usual
  account CSRF header. Use the session ID and the pause token from the
  same status response. A new attachment or changed save invalidates
  stale requests.
- Only when `canSaveAndRelease` is true, a confirmed save may include
  `"release": true`. The server checks the on-disk build, reopens and
  locks the matching revision, then asks the service to release exactly
  the exported tick. A changed pause, active viewer or mismatched receipt
  prevents release. Older services still support ordinary saves. Read
  status again after any conflict or unconfirmed request.
- To load, add `loadFlight` with the selected revision to the ordinary
  ready-ticket claim. A failed load never claims a fresh opening as a
  successful restore. A stale request needs a fresh status check.
- The browser never supplies a player, save bytes, build, path or guest
  command. Only the private service socket can export an exact paused
  flight. A new guest must return every byte before it can play.

## Test it

These checks use a local OIDC test provider, throwaway certificates and
disposable libraries. They need no real accounts or network access.

```sh
uv run pytest tests/test_player_accounts.py
uv run python -m tools.launcher.accounts_test   # two Chromium profiles, simulated VMs
uv run pytest tests/test_device_grants.py
uv run python -m tools.launcher.device_test     # Chromium consent, simulated native viewer and VMs
```

`accounts_test` signs in once and launches three games across browser
restarts. It also checks a return after an old bookmark and service
restart, invite reuse, cross-player isolation, temporary
sessions, lost-device removal with reauthentication, revocation during play
and an uninvited account. The VMs in these tests are simulated. They are not
GPU trials.

Use the [two-player tests](PLAYER-ACCEPTANCE.md#reproduce) for the desktop
keyring, isolated profiles, transfers, audio and failure during play.

### On a prepared GPU host

After [preparing the host](VM-GAMES.md#prepare-a-host) for Slipstream, run
this while idle:

```sh
.venv/bin/python -m tools.launcher.accounts_vm_test --rounds 2
```

Each round plays a real Slipstream VM twice in Chromium, once through the
owner's bookmark library and once as an invited player through this server.
The rounds alternate the order. Player rounds also check the `state.json`
identity, that a second player is refused while the only VM slot is in use,
and that revoking the player during play returns them to sign-in and releases
the VM. The host must be idle. On a shared host use the existing coordination
file. For example, run these separately, giving other users a turn in between.

```sh
.venv/bin/python -m tools.launcher.accounts_vm_test --rounds 1 --path owner --lock "$GPU_LOCK"
.venv/bin/python -m tools.launcher.accounts_vm_test --rounds 1 --path player --lock "$GPU_LOCK"
```

The test acquires that lock once per path, checks host load and reservations
inside it and waits for the test runtime directory to disappear before
unlocking. A busy lock skips the run by default. Use `--wait 60` to queue
for up to one minute. Missing coordination files are never created. The
test fails if the second player is admitted, sees the first player's VM
or the wrong identity is recorded.

On the GB10 development host (Ubuntu 24.04 ARM64, 720p60 AV1, 3 alternating
rounds, 2026-12-31):

| | Owner bookmark | Invited player |
| --- | --- | --- |
| VM ready | 4.5–4.7 s | 4.6–4.9 s |
| Play to stream stats | 1339–1349 ms | 1350–1358 ms |
| First frame | 27–30 ms | 34–39 ms |
| Flight input delay | 20–21 ms | 19–22 ms |
| Frame time | 18–19 ms | 18–19 ms |
| Bitrate | 7.9 Mbps | 7.9–8.2 Mbps |

The player's extra loopback hop added about 7 ms to the first frame. It made
no measurable difference to input delay or frame time. In every player round
the VM recorded the right player, the second player got
"Every game machine is in use", and revoking the first player sent them to
sign-in within 129–543 ms and released the VM within 1.2 s.

### Verify a save and a fresh worker

Run the offline store, guest protocol and simulated account checks first.

```sh
.venv/bin/python -m pytest -q tests/test_flight_save.py tests/test_vm_save_process.py
```

On an idle, prepared GPU host, run one bounded trial per invocation.
On a shared host, supply the operator's existing coordination file. This
test never creates a lock file. It makes its own local library, provider
and player and stops only that player's test service.

```sh
.venv/bin/python -m tools.launcher.vm_save_test --lock "$GPU_LOCK"
.venv/bin/python -m tools.launcher.vm_save_test --matrix --lock "$GPU_LOCK"
.venv/bin/python -m tools.launcher.vm_save_test --race --lock "$GPU_LOCK"
```

The short run measures click to first painted video frame and to a visible
boost response. It checks an exact guest receipt including score, position,
elapsed time and a private marker. The marker stays out of the report.
The extended run reconnects through a separate test server, then kills
that process during play. The independent VM must pause. The next server
opens the same account database, checks the complete flight and resumes it.
`library_restart` times the first reconnect and `process_loss` times the
next Resume after the crash. Both exclude server startup. The test also
reloads during play, moves to another browser, waits for encoder expiry
and checks that End followed by ordinary Play starts an independent race.
The baseline mode (`--baseline`) leaves the save option off. Its fresh
worker must return to the opening, which counts as lost progress.

Add `--preload` to prepare the replacement VM before clicking Load or
Play. The report lists the preparation time separately in `preload_ms`.
The `private_boot` and `restore_private_boot` flags report whether the
source and replacement used the optional private boot mapping.
Add `--h264` to simulate a browser that cannot select AV1. Chromium
must decode the actual H.264 stream and respond to boost. Run these
variants one at a time, releasing the coordination lock between trials.

Use `--race` to prepare one VM and have two browsers try to load the
same saved flight. The test adds a second, synthetic save and damages
only its checksum. The newer revision must be refused. Both browsers
must see the backup warning. Exactly one can attach and show the
recovered flight. The other must offer **Move here**. A new save must
restore both copies to working order. Look for `single_winner` and
`backup_repaired` in the report.

Use `--release` for a separate run with **Keep ready** enabled. It cancels
once and simulates a full disk at the account server. Both attempts must
keep the original VM and flight. A confirmed retry must remove the VM
service and cgroup before the test loads the flight on another worker.
`release_ms` measures from confirmation through service cleanup.
