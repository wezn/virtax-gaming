# Private player interfaces

This is the integration contract for the native viewer and save service.
Check the server's capabilities before offering an action. Pairing is an
opt-in extension. A missing endpoint means unavailable. Never fall back to
the owner bookmark, read another browser's cookies or ask for a password.

## Pair a native viewer

Use the configured HTTPS player origin only, with certificate and hostname
verification, no redirects, cookies, embedded browsers or proxy credentials.
The public client ID is `virtax-native`. The only scope is `play`. It covers
the player's current granted VM games, their shelf, game saves, streams and
signing out this device. It cannot manage accounts, approve a device, issue
invitations or control the host.

1. POST `client_id=virtax-native&scope=play` as
   `application/x-www-form-urlencoded` to `/oauth/device_authorization`.
   Add `remember=false` for temporary use or `remember=true` (default)
   to request a trusted device. The browser confirms the access and
   duration. Neither OAuth form accepts cookies or Authorization. Omit
   Origin on those two forms or send the exact player origin. HTTP 404
   means pairing is off or unsupported.
   Keep `device_code` in memory. Show `user_code` only in the pairing UI
   with `verification_uri` (the same origin's `/account`). Never add the
   code to a URL. The player signs in with their own invitation or existing
   account in a trusted browser, checks the code and explicitly approves
   or refuses access. A fresh provider confirmation may be required.
2. POST a form to `/oauth/token` with `client_id`, `device_code` and
   `grant_type=urn:ietf:params:oauth:grant-type:device_code`. Wait
   `interval` seconds before each poll (default 5). Continue only for
   `authorization_pending` or `slow_down`. Add five seconds to the interval
   on each slowdown, back off on connection timeouts and stop at
   `expires_in`. Ask before pairing again. Follow
   [RFC 8628](https://www.rfc-editor.org/rfc/rfc8628.html).
3. A successful token reply includes `access_token`, `token_type=Bearer`,
   `expires_in` in seconds, `scope=play` and a rotating `refresh_token`.
   Keep access tokens in memory. Persist only the refresh token, bound
   to this origin and local profile in a protected OS credential store.
   Without secure storage, offer a temporary session only. Keep its refresh
   token in memory until sign-out. The access token lasts up to 600 seconds.
   The grant uses the [same limits as browser sessions](ACCOUNTS.md#sessions-and-devices).
4. Send `Authorization: Bearer <access_token>` and the exact HTTPS
   `Origin` on every API request and WebSocket handshake. GET
   `/account/session` for `role=player`, `scope=play`, `name`, `player`,
   `remembered`, `expires` (absolute Unix seconds) and in-memory `csrf`.
   Fetch game art only under `/art/`. Bundle static assets locally. Keep using
   `X-Virtax-CSRF` on writes and send that value first on
   `/stream/ready`. Use the existing library, standby and stream protocol.
   Keep the last viewer precondition on resume and require confirmation
   and the current viewer lease for a move. A second player cannot move it.
5. At restart and before expiry, even while streaming, POST a form to
   `/oauth/token` with `client_id`, `grant_type=refresh_token` and
   `refresh_token`. Serialize renewals per device and atomically replace
   the stored secret. Renewal keeps the same device, CSRF and live stream.
   [Refresh token reuse](https://www.rfc-editor.org/rfc/rfc9700.html#section-4.14)
   revokes the device. Never retry a possibly spent refresh token.
6. POST `{}` to `/account/signout` to remove this device, then forget
   local credentials. On an interrupted sign-out, remove it from
   **Account** in a trusted browser. Treat `invalid_grant`, HTTP 401
   and stream close 4401 as loss of access. Stop sending controls and
   do not reclaim a session automatically. Closing the app normally can
   leave an explicitly remembered device paired.

The server rechecks access when commands leave the queue. A response can
be lost after a reservation was accepted or a save was committed. On the
next authorized visit, read the current library and pause or save revision
before offering another action. If a bearer expires during a write on a
device that can still renew, the server returns HTTP 409 to avoid an
automatic repeat. A change in game grants can also return 409 or close
a stream with 4004. Refresh the library and respect its current game list.

The separate temporary browser-session client must also send
`X-Virtax-CSRF` on library, status, game art and other API reads after
the initial `/account/session` lookup. Update that client together with
the server. Paired desktop apps still use a bearer on reads and require
no change.

## Keep saves separate

The account server supplies a verified `User.id` and `Accounts.storage(id)`.
[The identity contract](ACCOUNTS.md#identity-contract) stays
`{player, role, games}`. Never accept an identity, destination, filename,
provider, profile or save payload from a client. A game grant is checked
on the server. The client submits only the current session, pause,
revision and action described in the [flight save API](ACCOUNTS.md#library-contract-for-flight-saves).

Only game-specific, validated records go under `players/<id>/saves/`.
On every reopen check the contract on the same directory descriptor used
for access. `identity.verified(storage, player, game="slipstream")` holds
the shared player lock and requires the game in that contract. Continue
to check the live account grant at admission and in the player service.
Keep the save directory lock for every read, write and pinned restore.
A private launcher profile has a separate `players/<id>/profiles/`
directory and its own exclusive lifetime lock. Never recurse through the
player root to make a save, template, snapshot, shader contribution or
transfer. Moving a screen transfers a viewer lease only. Account logout
and device removal preserve private data. Final cleanup must first revoke
access, wait for this player's VM units and storage users to exit, and
target only this player's validated directory. Refuse ambiguous ownership
or a busy lock. Other players remain online.
