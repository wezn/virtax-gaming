# Host guide for a private trial

Use a private network you already control and separate provider accounts.
This guide does not publish the service. The owner keeps the existing
private bookmark. Give friends only the player origin and their individual
invitations. No player needs the host bookmark, a host login or a store
password. Run these commands locally as the server's Linux user.

## Prepare two places

1. Start with the [HTTPS and OIDC setup](ACCOUNTS.md#turn-it-on). Leave
   accounts disabled until ready. Keep the listener on loopback behind an
   existing trusted HTTPS proxy or on a private interface with TLS. Disable
   access and request-body logging at the proxy, including callback queries
   and authorization headers. Bypass shared caches. Never proxy the owner's
   library at this origin.
2. Use built-in, offline games that you can share. Enable the desired
   `virtax_range` and/or `virtax_slipstream` flags in the host catalog.
   Run `python -m tools.launcher.players games` for the actual grant IDs.
   Host desktops, launcher entries, discovery folders, store sessions and
   shortcuts stay private. A game grant confers no license or entitlement.
3. If [capacity measurements](CAPACITY.md) support two guests, set
   `max_vms` to 2, `max_vms_per_player` to 1 and `yield_to_owner` to true
   in the player configuration. Preloads and paused guests still count.
   The host's VM service limits also apply. Enable `native_pairing` only
   for a client that follows the [device contract](PLAYER-INTERFACES.md).
   Apply configuration changes by restarting the player server when idle.
4. Run `python -m tools.launcher.players check` while accounts are still
   disabled. Compare the games, limits and optional features with your plan.
   This check is offline and changes nothing. Then set `enabled` to true.
5. Run `python -m tools.launcher.players serve` in a dedicated terminal.
   In a second terminal define a local helper for the commands below.

```sh
trial_players() { python -m tools.launcher.players "$@"; }
trial_players games
trial_players list
```

See the [provider support matrix](PLAYER-PROVIDERS.md) before enabling
any launcher. The only player launcher prototype is an offline Slipstream
simulation. It is off by default. See the [two-player acceptance report](PLAYER-ACCEPTANCE.md)
for what was actually tried, including the cost of fresh guests.

## Invite each friend separately

For a two-hour visit with an hour to accept each invitation, use two new
private files in a private runtime directory. Replace the sample labels
with local nicknames. Do not paste the files into chat, logs or Git.

```sh
trial_players invite --label Alice --game slipstream --hours 1 \
  --access-hours 2 --max-vms 1 --output "$XDG_RUNTIME_DIR/alice.invite"
trial_players invite --label Bob --game slipstream --hours 1 \
  --access-hours 2 --max-vms 1 --output "$XDG_RUNTIME_DIR/bob.invite"
trial_players list
```

Share each file's contents with its intended recipient over a private
channel and remove the file after delivery. The link is a one-use
capability. The first **new** provider identity to redeem it becomes that
player. The label is for the operator and does not verify who opened it.
Choosing an already-enrolled identity leaves the new invitation unused
and shows a warning. A new player should reopen the link and choose
their own account. A returning player can sign in without an invitation.
Check the redemption privately with each friend.
Cancel a misplaced unredeemed link. Revoke a misredeemed player immediately.

An invite defaults to 24 hours and can last one minute to seven days.
The optional access period starts at redemption and can last one minute
to 365 days. Omission leaves the account active until revocation or a
subsequent deadline. Browser, device and player deadlines all apply.
The earliest applicable one ends access. Closing a device never extends
the player's deadline. These deadlines require a correct host clock.

## Returning on a trusted device

Use a private browser profile or a separate OS login for each person.
Anyone who can open an unlocked trusted profile may be able to resume play.
On a shared computer, use temporary access. Sign out of Virtax and the
identity provider, then close the browser profile before handing it over.
Closing a window can leave a session active. A new sign-in in the same
profile can clear old Virtax tabs, but opening a new page still uses the
active account.

If the sign-in page cannot check a trusted device, choose **Try again**
when the connection returns. If a sign-out is interrupted, keep the
browser private. Choose **Check again** to check the original session.
This never sends another sign-out. If the same account is still open,
retry sign-out or remove the device from another trusted browser.
A signed-out tab alone does not confirm **Sign out everywhere**. If the
other devices are in doubt, check them from a trusted browser or ask
the operator to use the player's `sign-out` command.

For a trusted desktop, follow [Pair a desktop app](ACCOUNTS.md#pair-a-desktop-app)
while signed into your own player account. Check the name and code before
approving. Without a working OS credential store, use temporary access.
A remembered browser and a paired desktop are two distinct grants. If
both are lost together, remove both from another trusted browser or ask
the operator to sign out all of your devices.

If an approval or removal was interrupted, check **Account** and choose
**Refresh devices**. A desktop appears only after it finishes pairing.
If a player approved a code in error, have them sign out everywhere or
run `trial_players sign-out "$alice"` for that player. This also invalidates
pending approvals from their signed-out browsers.

## Operate the trial

Use the short invite ID or full player ID from `trial_players list`.
Timestamps are Unix seconds. Use the device ID from `devices` for a lost
device. Match the short ID on the player's **Account** page to the end of
the full device ID in the operator's list. The page shows at least four
digits and adds more to distinguish similar entries. Check last use as
well, then give `remove-device` the **full** ID. If the lost device cannot
be identified, use `sign-out` for that player. A short ID identifies one
sign-in and cannot authorize access. Never ask for a pairing code or token.

| Command after `trial_players` | Effect |
| --- | --- |
| `cancel-invite "$invite"` | Cancel one unused link. Create a fresh link if needed. |
| `grant "$alice" --game range --game slipstream` | Replace Alice's entire grant. A change closes her viewer when the library rebuilds and releases her withdrawn VMs. She can resume retained games. |
| `quota "$alice" --max-vms 0` | Block new starts. Existing guests retain their places. Use 1 to 8 to tighten the host limits, or `--inherit` to remove this override. |
| `expire "$alice" --hours 1` | Set access to end one hour from now. Only active accounts can be extended. |
| `devices "$alice"` | List active browsers and paired apps, with coarse device details and last use. |
| `remove-device "$alice" "$device"` | End only that device, including its renewal and open streams. Other devices can resume a paused game. |
| `sign-out "$alice"` | End every browser and app session for Alice. She can sign in again with her own provider account. |
| `revoke "$alice"` | Block sign-in and renewal, close streams and release her VMs. Keep her data for now. |

A second browser shares the same player's limit. A confirmed screen move
needs that player's current viewer lease. A full pool refuses new starts.
Resume an existing game or ask its player to release an unused guest.
Avoid stopping another player's service to make space.

The server rejects new requests and rechecks queued commands on device
removal. It checks open streams about once per second. VM retirement can
take longer. Check the library from a trusted screen before retrying any
interrupted action. A guest may already be paused or a flight already
saved. A disconnected player may lose unsaved progress when access expires.
Arrange a save before planned withdrawal. To end a trial, cancel unused
links and revoke each enrolled player. Stopping the server alone leaves
the database, remembered devices and potentially paused services in place.
Changing the feature flag takes effect at the next server start.

## Recovery

You can repeat `trial_players revoke "$alice"` after an interruption. The
first revocation time stays in place. If `revoke` or `grant` exits with
**Access updated. Could not confirm every VM shutdown**, the access
change has already taken effect. Check `trial_players list` before
retrying. Repeat the revoke for the same ID, or repeat the grant with the
**current intended list** of games. Each grant replaces the whole list.
The running server also retries withdrawn games when it sees their state.

A service that is still starting or stopping may have no state file yet.
Allow it to finish and check again. If the warning persists, check that
player's service and private runtime directory. A missing, damaged or
mismatched ownership record needs inspection. Never force a stop based
on the directory name alone or delete the directory to free a place.
Leave the player revoked until their services have exited before cleanup.

If a friend loses an entire provider account, revoke that player and
invite the new identity separately. Never transfer profiles or saved
state between identities. If an invitation file cannot be written, the
new link is cancelled. If the sign-in page reports a storage error,
check private storage and run `trial_players list`. A failed registration
transaction leaves the link unspent and keeps any previous sign-in.
On a shared computer, keep that browser private. If the link is still
open, the intended player can reopen it and try again. If it shows as
redeemed, verify who joined. A reply can be lost after registration.
The enrolled player can sign in again without the link.

If the service cannot confirm a rollback or the new directory changed,
it leaves the directory for private inspection. A crash between filesystem
and database writes can also leave an unregistered directory. Never
assign it to a new player or remove it by matching a nickname.
If a shelf or save becomes unavailable after a storage restore, stop
writes for that player. Verify the directory and its `identity.json`
against the account ID before restoring the original files. Never edit
a player ID to make a mismatched file load. New shelves also carry an
internal ID. A legacy shelf without one stays readable until its next
edit adds the ID. Older servers ignore this field and may drop it on edit.

Leave interrupted writes in place for the current service to check. Never
rename a temporary file into a saved flight. A complete legacy
`.flight-next` file needs the matching build and slot to verify ownership.
If neither generation remains, retry saving with that build before
revocation or keep the data for private inspection. Before downgrading,
finish pending saves with this version. Older cleanup tools reject the
new `.next` filename. Committed flight files keep their original format.

Before rolling back to software that predates quotas and deadlines, revoke
affected accounts and cancel open invitations. Older servers cannot enforce
these additional limits.

## Remove a test player

**Revocation retains the identity block. Purging removes it.** Keep a
revoked record if the same provider identity must stay blocked even when
it acquires another invitation. Purge only when the player and operator
are finished with the data. This permanently discards private favorites,
saved flights, simulated launcher profiles, sessions, device grants,
the redeemed invitation and the local link to the provider identity.
It cannot undo purchases, close a provider account, remove app
credentials from an offline device or erase backups. It makes no claim of physical secure erasure.

1. Check the exact player ID and label with `trial_players list`. Use
   `trial_players revoke "$alice"` even if access has expired. Allow the
   library to close and the VM to finish releasing. Bob can stay online.
2. Preview with `trial_players purge "$alice"`. Check the player ID,
   file count and byte count. A preview always has `removed: false`.
3. Only after checking the target, use
   `trial_players purge "$alice" --confirm "$alice"`. Check for
   `removed: true`, then verify `trial_players list` still shows Bob.
   An interrupted confirmed removal can be retried with the same ID.
   Until removal finishes, sign-in remains blocked.

A runtime directory, pending release or open library, profile or save
blocks deletion. Retry after it closes. Unexpected contents, shared files,
links, damaged saves and mismatched identities require private inspection.
Never bypass the checks by deleting the players directory. Avoid restoring
old account backups over a live store. They may restore old sessions and
revoked or deleted data.
