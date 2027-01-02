# Player launchers and provider support

**No real store sign-in is available to invited players.** For a private
trial, use only games you have permission to offer each player. Give
each person a [separate invitation](PRIVATE-TRIAL.md) and have them sign
in with their own identity. Never give out the owner bookmark or move
a store login from a host desktop into a guest.

| Service or game | Invited player support | What persists |
| --- | --- | --- |
| Player sign-in | Configured HTTPS OIDC provider supporting fresh authentication, a signed `auth_time` and account selection. Only the local simulation was tested. | The player service links issuer and subject to an internal player ID. A trusted browser or [paired app](PLAYER-INTERFACES.md) gets a separate revocable session. |
| Slipstream and Vector Range | Built-in offline VMs when explicitly granted. No store account needed. | Each player has their own shelf. A paused game lasts until its service ends. Optional [Slipstream saves](ACCOUNTS.md#save-a-slipstream-flight) persist separately. |
| Slipstream simulated launcher | Optional offline prototype. The guest creates a synthetic account on first boot. No entitlement, purchase, provider token, password or MFA flow. | A private synthetic marker and successful boot count. No guest disk or profile directory is exported. |
| Host-registered [portable games](VM-GAMES.md) | Only operator-selected, permitted offline games that need no login. No provider integration or certification. Keep user data and store programs out of every included file and directory. | Disposable game state. No launcher profile support. |
| Steam, Prism/Minecraft, other desktop launchers and store-backed titles | Owner desktop only. No player integration, account migration or license sharing. | No player-side store credentials. The owner remains responsible for their private desktop. |
| Any real provider-managed session in a player VM | Unsupported. A different player launcher setting prevents startup. | None. |

## Try the simulated launcher

1. With the player service idle, release existing Slipstream guests. Keep
   the ordinary owner catalog unchanged except for enabling the built-in
   game with `"virtax_slipstream": true` in `library.json` if needed.
2. In the private `accounts.json`, add
   `"player_launcher": "simulated-slipstream"`. The default is `"off"`.
   Use the same [player server](ACCOUNTS.md#turn-it-on) and normal
   `slipstream` game grant. There is no launcher-specific invitation,
   password prompt or client-selected provider.
3. Each player opens their own library and chooses Slipstream. The
   catalog marks it **Offline simulated launcher**. The first successful
   preload creates that player's synthetic profile. Ending and preparing
   another guest uses the same marker and increments its count. Resume
   and **Move here** keep the current VM and do not start a new launch.
4. To roll back, finish each profiled game and release reservations,
   stop the player service, remove the setting or set it to `"off"`, then
   restart. A still-running guest in a different mode appears unavailable.
   Return to its original mode to finish and release it. Leave the profile
   private. Use the [revocation and purge steps](PRIVATE-TRIAL.md#remove-a-test-player)
   on this version before downgrading if the test player should be erased.
   Older cleanup tools can refuse a populated profile directory.

## Storage and failure behavior

The private service locks `players/<id>/profiles/` exclusively before
opening a worker. It checks the identity and game contract. Each new
guest boots from the base OS on a dedicated worker and network. Before
staging the request, the service verifies one guest, its own disk, no
attached data volume, no checkpoints and internet disabled on the expected
network. Shared shader use, contribution, checkpoint capture and restore
are disabled for these guests, including **Keep ready** replacements.
Expect a fresh boot cost on every replacement.

A fixed guest script accepts a new request or a returning marker and
count. It removes the request and runs only the built-in game. The service
reads and removes the receipt, verifies it against the previous record
and checks the opening frame and pause before publishing a single 68-byte record named
`simulated-slipstream.bin`. It writes a private staging file, syncs it,
replaces the old file and syncs the directory. An interrupted boot may
leave the old record or a complete new one. A staged file is never loaded.
A locked, damaged, redirected or wrong-player record blocks launch. Resolve
the storage problem privately before retrying. Never reset a profile by
copying another user's data.

Logout, device removal, grant withdrawal and revocation retain the
profile. Only confirmed cleanup deletes it. Saves contain game state
only. Screen moves transfer control of a live stream within one account.
No player API reads the marker, accepts profile bytes or exports a guest
filesystem. Local permissions and a player-bound checksum help detect
mistakes. The file is unencrypted and a trusted administrator can change
it. This prototype is unsuitable for real store secrets.

## Requirements before considering a real provider

Keep real stores disabled. A future integration would need permission
for this use and authorized test accounts, supported per-player VM and
device isolation, protected storage and key management, a restricted
provider network policy, and tested sign-out, revocation and deletion.
The provider must handle sign-in, prompts, MFA, device limits, license
checks and reauthentication within that player's isolated session.
Never collect credentials, automate a challenge or reuse the owner's
entitlements. No real store was tested here.
