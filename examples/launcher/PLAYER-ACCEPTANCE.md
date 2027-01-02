# Two-player private trial

**Passed for the tested offline games on one local host.** Alice and Bob
used different invitations, accounts, trusted clients and game VMs. The
identity provider and optional launcher were simulations. Every session
used disposable data. No friend was contacted, no store was connected
and no public endpoint was exposed.

Use the [operator guide](PRIVATE-TRIAL.md) and
[provider support matrix](PLAYER-PROVIDERS.md) to plan a private test.
Keep real stores on the owner side. A login to the player service grants
no store entitlement.

## What was tested

The January 2027 runs used an Ubuntu ARM64 GB10, the app's pinned worker
source `6610f7895`, a local test CA and signed OIDC responses. Chromium
accepted the disposable certificate in the test profile. The desktop and
provider clients used the test CA. The two-player tests allowed one VM
per player. Starts were staggered to check host load between them. Both
players then streamed at the same time. Every hardware run held the
shared lock across idle and load checks, execution and teardown.

| Exercise | Observations |
| --- | --- |
| One available VM | In the initial 1080p60 baseline (`5274d80` plus the isolated runner), both the disposable owner bookmark and invited path worked. With Alice playing, Bob saw no session and got HTTP 409 on a start. Revocation returned Alice to sign-in in 887 ms. Her VM directory was gone after 1.5 s. |
| Two browsers | Two different single-use invitations, two persistent Chromium profiles and two provider sign-ins total. Both returned after restarting Chromium and the player service. Alice's favorite stayed off Bob's shelf. Their simultaneous Slipstream sessions had different identities, reservations and controls. |
| Saves and profiles | Steering in opposite directions produced opposite positions and different save markers. Both exact saves loaded in replacement VMs. Each player's slot refused the other's revision. A foreign load also failed at VM claim and left the ticket usable. Each simulated launcher kept its own marker and advanced from one launch to two. Neither launcher marker occurred in either exported game state. |
| Two paired desktops | The actual desktop pairing and gateway code renewed both grants after reconstructing each client from only its refresh token. Both foreign tickets and both cross-player transfers were refused. A stale move and an unconfirmed takeover failed. Alice's confirmed move closed her old viewer, released held keys and left Bob's steering intact. |
| Lost device and purge | Removing Alice's app closed its stream with 4401 in 9 ms on loopback. Its next library request and refresh failed. Her browser saved and resumed the same flight. After stopping only her VM service, the runner revoked Alice and previewed deletion. Confirmation removed her four files, account and redeemed invitation. Bob received 166 frames across cleanup, renewed and changed controls. His session, profile and invitation survived, and his saved flight matched the original export byte for byte. |
| Guest failure | The runner stopped Alice's one disposable guest via its private worker handle during play. Bob received 407 frames through recovery and acknowledged new controls on the same session. Alice's new guest was ready in 4.44 s with her original synthetic marker. |
| Audio and logout | With two Vector Range guests, each shot produced five non-silent PCM packets for the shooter and zero on the other connection. Signing out Alice closed her stream with 4401. Bob received at least 30 more frames in the same session. |
| Shared starts | Even with clean graphics and shader generations available, simulated launcher guests reported fresh boots. The device case requested shader contribution in the catalog. Before and after the protected runs, all 23 builder entries retained their names, device and inode numbers, sizes and change and modification times. |

The `devices` exercise used network clients with in-memory credentials.
A separate Linux check restarted desktop client code in new Python
processes with private D-Bus sessions and GNOME keyrings in two temporary
homes. It used the app's credential store and networking without opening
a graphical window. Both players returned
after the service restart and rotated their grants. Alice's removed grant
was forgotten on restart. Bob could still return and sign out. The check
looked for plaintext test tokens in regular files in the disposable homes.
It cannot certify the OS store or a locked or compromised workstation.

Offline regression tests cover origin, cookies, CSRF, device consent,
polling, expiration, replay and concurrent renewal, owner-only routes,
disjoint catalogs, quota changes and access withdrawal during play.
Storage tests inject setup and write failures, hold profile and save
locks, swap directories and retry an interrupted purge. They verify that
failed setup leaves the invitation unspent, previous complete data remains
readable and a purge cannot unlink unexpected or shared files.

In a simulated Chromium trial, the host replaced Slipstream with Range
while Alice had a game settings dialog open. The dialog closed and a
late response to a favorite change could not put Slipstream back on
screen. Restoring the grant restored the favorite. Adding a game while
Alice played Range closed her viewer. She resumed the same Range
session. Withdrawing Range returned her to the updated library without
another login. An empty library and a missing build offered help and
refresh without owner installation steps. The separate owner suite
still exercised setup.

The `profiles` exercise also changed Alice's grant after she saved and
released her real Slipstream VM. The browser hid the flight and the save
store refused to load it. Restoring Slipstream brought back the favorite
and the exact saved bytes. Bob's original session responded to boost and
release throughout. Both browsers loaded their own saves in replacement
VMs. The launcher and identity provider were simulations. Cleanup passed
and all 23 prepared builder entries kept their metadata.

Startup tests placed a file, link, directory and idle or listening
socket at the player's proxy path. Each stayed untouched and the service
refused to start. A child process exited without cleanup. The next start
removed only that recorded socket and refused a replacement. Through a
temporary proxy socket, Alice and Bob each saw only their granted game
before and after a restart. Requests using the owner's host, another
origin or the other player's session check were refused.

In a persistent Chromium profile, Alice signed in once and closed the
browser. The test advanced the service clock by a day, reopened an old
bookmark that returned 404 and restarted the browser and player service.
After the previous cookie's one-minute grace period she could open the
library. One minute later a reload still showed Alice, with no second
provider sign-in. Scripted clients also checked that a late reply could
not replace the new cookie after sign-out or a switch to Bob.

A separate Chromium test deliberately reused one temporary browser
profile with a simulated Range guest and provider. Alice had a game,
a pairing form and a partially loaded account page open. When the test
database refused to create Bob's session, the browser explained how to
retry. Alice kept her session and Bob's invitation stayed open. Bob
then accepted the same invitation. The old pages returned to sign-in.
A tab without notifications did so when it regained focus. Bob still had only
Slipstream. Blocking his sign-out request showed a warning. Retrying
from the device list ended his session and cleared the other tab.
This checks a handoff in one browser. It cannot protect an unlocked
profile from another person opening a new page.

Chromium also dropped the trusted sign-in check, a sign-out request,
and replies to successful local and account-wide sign-outs. A retry
of the sign-in check opened Alice's account without contacting the
provider again. When both sign-out and the follow-up check were
interrupted, the page hid her account and offered a read-only retry.
Only the account-wide sign-out ended her second device. Bob's stream
continued on the same simulated guest.

In a separate shared browser profile without tab notifications, the
test held Alice's sign-out response body until Bob had signed in. Her
old tab stayed out of his library and Bob could reload it. Four scripted
tests held the old viewer's shutdown during local sign-out, sign-out
everywhere, removal of the current device and an account switch. Each
kept the later browser sign-in and closed the original stream with 4401.
The server commits revocation before replying. It tracks socket shutdown
separately so a slow viewer cannot delay the cookie change.

A separate scripted test forced a database commit to fail after creation
of the private directory. The service discarded the new directory, left
the invitation open and retained the other player's favorites. The same
invitation worked after restart. Replacing the directory or its identity
file during registration blocked the attempt and left the replacement
untouched. A lost reply **after** a successful commit preserved the
registered player and directory.

The Chromium consent exercise also enrolled two scripted browser clients
with the same browser and OS and deliberately matching last four ID
digits. At 360 pixels wide, the device list distinguished both. Removing
the first left the second signed in. After the operator set a two-hour
limit, desktop approval and the device list showed the local deadline.
This exercise used simulated guests and a cookie-free test app.

The same exercise delayed the desktop's first token request until after
the automatic device check. Returning to the account page showed the
desktop and the new deadline without a reload. Chromium dropped a
removal before delivery, then lost the reply to a successful removal.
The page distinguished both outcomes without sending another removal.
An older list arriving last did not restore the entry. Alice's app
lost its stream and could not renew. Bob kept receiving frames. Separate
checks dropped the pairing confirmation and interrupted both a browser
removal reply and the follow-up read. A manual refresh recovered the
device list.

## Returning in two Linux desktop windows

The `desktops` exercise runs two instances of the Linux app from source.
Each has its own temporary home, Xvfb display, D-Bus session and GNOME
keyring. Each player accepts a different invitation in a separate Chromium
profile. The test handles **Open the page** within that profile, checks
the text supplied to the app's pairing screen and compares it with the
browser confirmation before approving. It observes only the disposable
server's short codes. No code appears in a command, URL or report.

Both apps exit. After the player service restarts, new app processes
open the original keyrings. Each must renew into the correct library
without another provider visit. The runner sends opposite SDL key presses,
checks each game's input and renews both grants while playing. Alice
removes her desktop from the browser. The runner checks that her app
closes its connection, clears the saved grant and stays signed out on a
third start. Bob must draw more pictures during removal and restart,
release his key, renew on the same session and sign out. Both browser
grants must remain.

The app uses its real event loop with software AV1 decoding, virtual
displays and dummy audio. The test drives the page directly instead of
opening a system browser. It does not exercise a packaged install, a
physical screen or a speaker. The offline version uses test cards and
checks input at the simulated guests. With real guests the runner checks
the control bits in each game's video headers. Both versions use a local
test identity provider.

On application revision `1373875` with this runner and two real
Slipstream guests, both started fresh with the simulated launcher.
Removing Alice's desktop returned its window to sign-in in 55 ms.
This includes the Chromium click, closing the connection and forgetting
the grant. Bob drew 59 more frames from just before the click through
Alice's restart. Both users needed just one provider visit each. All 23
prepared builder entries retained their metadata and cleanup passed.
One loopback run gives no timing guarantee.

## Operator changes during play

A second set of checks used the service on main at `01a00a8` with the
`operator` exercise below. The command handler used the test account
database, private catalog and disposable service registry. Two scripted
browser clients accepted invitations from separate private files (0600) through
the local OIDC provider. The runner removed both files. Both Slipstream
VMs, the HTTPS service and the paired app's client code ran locally.
The launcher and its accounts were simulated. Range appeared in the
test catalog but did not boot in this exercise.

While Bob steered, the operator replaced Alice's grant with Range.
The same browser saw only Range, and Slipstream refused to start.
Restoring her grant made Slipstream available again. A zero quota
refused a new reservation. After removing the override, the runner held
the test service's admission lock until Alice's paired app was waiting,
then removed that app. The waiting request failed, its renewal failed
and no VM appeared. Her trusted browser could still play.

The operator then gave Alice one hour of remaining access. Advancing
only the disposable account service clock by 3,601 seconds left Bob
within his two-hour grant. In this one run Alice's stream closed with
4401 after 98 ms and her VM directory disappeared after 663 ms. Her
profile remained until the operator revoked the account, previewed
three files and confirmed removal. Bob's account and redeemed
invitation remained. His viewer received 72 frames after the clock
change and acknowledged new input on the same session. All 23 shared
builder entries kept their metadata. The times depend on the stream
check and cleanup intervals. They are not upper bounds.

A repeat on the shutdown recovery branch used two real Slipstream VMs.
Alice's stream closed 4 ms after the clock jump, and her runtime
directory disappeared after 618 ms. The operator repeated her revoke
before previewing and deleting her three files. Bob received another
70 frames and changed controls on his original session. Teardown passed
and all 23 builder entries were unchanged. The repeated command simulated
a lost reply. No real service manager failure was injected.

With simulated services, a failed stop on Alice's first VM still allowed
the second to close. The command reported the incomplete shutdown. A
fresh command retried just the first VM, preserved the revocation time
and left Bob signed in. A separate check restored a game during cleanup
and verified that the next stop respected the new grant. Missing, linked,
oversized or mismatched ownership records never triggered a service stop.

The queue regression tests also exercise removal during a screen move,
a slow reservation claim, a save and a delayed library response. A
successful renewal retains its place. After a write with an uncertain
outcome, check the current library before trying again.

## Local measurements

These four runs used the application on main at `dcad86d`, with only
the test harness supplied from the acceptance branch. Both checkouts
used identical Slipstream binaries and shader. Chromium used software
decoding and drawing. Values are milliseconds.
Each pair gives Alice first and Bob second. Each row represents one
two-player exercise with 1080p AV1 guests.

| Local builders | Simulated launcher | Preload to ready | Play to first draw | Play to boost draw | Alice loads from off | Bob loads from ready |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Absent | Off | 4802 / 4829 | 33.5 / 44.5 | 53.2 / 64.2 | 4322.4 | 51.5 |
| Absent | On | 4395 / 4330 | 29.9 / 47.6 | 49.8 / 70.9 | 4353.2 | 60.1 |
| Prepared | Off | 2534 / 2562 | 41.0 / 53.6 | 59.9 / 75.1 | 2637.1 | 59.3 |
| Prepared | On | 4431 / 4310 | 35.4 / 52.3 | 56.1 / 74.9 | 4370.4 | 57.0 |

With the checkpoint available, the ordinary guests both restored it.
Fresh profiled boots took about **1.8 seconds longer** on average in that
pair. Preparing the checkpoint took 7.6 seconds and preparing the shader
generation took 13.4 seconds, each once and outside the launch timings.
The browser cases left shared shader use off in both modes. The separate
desktop test covered the explicit contribution setting. The uncached
runs are too few to infer a speed advantage for either path.

These are small loopback samples. Preload runs from the start of the
browser click action until the VM reports ready. The two load columns
measure from clicking Load to the first restored draw. Both play columns
start at the Play click. The browser clock measures the first canvas
draw and the first draw carrying a boost response after a synthetic
keypress. It excludes physical display and controller delay. Audio counts
measure packet routing before playback. Metadata comparisons detect
writes to the prepared entries. They do not prove cryptographic isolation,
absence of all side channels or suitability for real provider secrets.

## Reproduce

Start in a disposable checkout with the matching worker in `VIRTAX_SRC`,
the project's [development environment](../../CONTRIBUTING.md) and
Playwright Chromium. Run the offline checks first. The browser journeys
use simulated VMs and a local provider. The keyring test skips without
Linux Secret Service, `libsecret`, `dbus-run-session` and
`gnome-keyring-daemon`.

```sh
.venv/bin/python -m pytest -q tests/test_player_*.py tests/test_device_grants.py \
  tests/test_admission.py tests/test_vm_admission.py tests/test_flight_save.py
.venv/bin/python -m tools.launcher.accounts_test
.venv/bin/python -m tools.launcher.device_test
```

For the desktop window checks, also install Xvfb, xauth, Mesa software
rendering and the [native build dependencies](../../clients/native/README.md#build-on-linux).
Use Linux with GNOME Keyring and the Secret Service dependencies above.
Start with simulated guests and verify that the report says
`"real_vms": false`.

```sh
make -C clients/native
.venv/bin/python -m tools.launcher.player_desktops
```

For real guests use a [prepared host](VM-GAMES.md#prepare-a-host) with
the local Slipstream build and, for audio, the Vector Range runtime.
Run as the unprivileged service user. Use no personal accounts, games,
volumes or desktop. Set `GPU_LOCK` to the operator's **existing** shared
coordination file. Run each command separately, allowing others a turn
between runs. The harness takes its own lock. A busy host is a skip.

```sh
trial_run() {
  .venv/bin/python -m tools.launcher.player_acceptance "$1" --lock "$GPU_LOCK"
}
trial_run ordinary
trial_run profiles
trial_run devices
trial_run desktops    # also needs the Linux desktop setup above
trial_run operator
trial_run audio
trial_run failure
```

For the prepared comparison, run `trial_run prepare-checkpoint` and
`trial_run prepare-shaders` separately before repeating the browser cases.
These optional commands create one clean checkpoint and one shader
generation under this checkout's `.build/slipstream`. They refuse an
existing destination. Keep the build private and disposable. The
`failure` case deliberately terminates only its own isolated guest.
Use the [one-slot comparison](ACCOUNTS.md#on-a-prepared-gpu-host) to
repeat the owner and full-pool checks.

A successful run prints a summary with `clean` set to true. A missing
runtime, error or skip provides no acceptance evidence. The harness
closes the disposable player service and waits for its VM units to
disappear. Never stop unrelated units or clear an occupied host. Remove
only your own test build after it is idle. For a configured private
trial, use [revocation and confirmed removal](PRIVATE-TRIAL.md#remove-a-test-player)
and [disable the simulated launcher](PLAYER-PROVIDERS.md#try-the-simulated-launcher)
before downgrading.
