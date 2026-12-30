# Operating a live playtest

The studio is designed for a single trusted operator on one prepared GPU worker. Run `./ptm health` from that account. For a quick check in the studio, select the engine badge in the top bar. The activity list is local, bounded and reset on restart. The panel does not show note contents or credentials.

Use the [backup and restore procedure](backup.md) for long-term saved games and playtest results. A suspended room still needs its original worker.

## Health and metrics

| Probe | Where | Meaning |
| --- | --- | --- |
| `GET /health` | Both listeners | Process is responding. Use for liveness only. |
| `GET /ready` | Both listeners | HTTP 200 when ready and 503 when startup, drain, a worker failure, a broken source or resource pressure prevents play. A full queue is normal. |
| `GET /api/ops` | Local, creator credential | Cached worker health and recent operations. Equivalent to `./ptm health`. |
| `POST /api/check-viewer` | Local, creator credential | Run one anonymous check of the configured viewer site. Accepts an empty JSON object only. |
| `GET /metrics` | Local, monitoring or creator credential | Prometheus text. `./ptm metrics` uses the local creator key. |

For continuous scraping use a separate key. Create it once in an owned directory outside the checkout. Set `PTM_STATE_DIR` as in [Saved runs and upgrades](setup.md#saved-runs-and-upgrades).

```sh
umask 077
mkdir -p "$PTM_STATE_DIR"
.venv/bin/python -c 'import secrets,sys; open(sys.argv[1],"x").write(secrets.token_urlsafe(32))' "$PTM_STATE_DIR/metrics.key"
./ptm run --recover --metrics-key-file "$PTM_STATE_DIR/metrics.key"
```

Use a local Prometheus scrape target. The key file path must also be accessible to that process. The monitoring credential cannot control the studio, open sockets, list archives or retrieve player state.

```yaml
scrape_configs:
  - job_name: play-this-moment
    scrape_interval: 15s
    authorization:
      credentials_file: /absolute/private/path/metrics.key
    static_configs:
      - targets: ['127.0.0.1:7850']
```

Watch `ptm_ready`, `ptm_worker_probe_age_seconds`, `ptm_worker_disk_free_bytes`, `ptm_offline`, `ptm_waiting` and `ptm_returns`. Use `ptm_admissions_total` to separate new, resumed and refused arrivals. `ptm_action_seconds` measures HTTP actions including the time spent waiting for the worker. Repeated delivery requests count as separate requests even when the game acts once. Frame counters measure complete images and regions sent into the socket. The byte counter covers the image payload only. Use the [motion check](#checking-the-browser-experience) to measure browser presentation.

Use `ptm_stream_views` to catch a disconnected browser source. A connection counts once the studio sends a complete display update over the current read-only link. Closing the connection or replacing that link removes it. Browser previews count too. The studio shows a dot on **Stream view**, a live count in the dialog and a warning if the last view drops during a round. Check the actual picture in OBS separately. `ptm_lobby_kept` and `ptm_recovery_enabled` show whether the pinned link and the room, respectively, are set to survive a restart.

While no room is open, `ptm_new_room_seats` estimates how many player copies the current GPU worker can prepare, up to eight. It accounts for the shared capture and reserves. The estimate is unavailable during a room, in saved review, on a stale probe and in software mode. A low estimate appears as a private warning. Current games stay available. See [host sizing](setup.md#launch-on-virtax) for the startup calculation.

## Check save capacity

Before sharing, open **Studio health** or run `./ptm health`. The creator gets a banner when Results has eight or fewer free batch slots, when disk space is low or when storage cannot be checked. Test history warns at four free report slots. Saved runs warns below 3 GiB available for GPU archives. Leave additional space for a pair of snapshots.

| Private metric | What to check |
| --- | --- |
| `ptm_results_slots_free`, `ptm_history_slots_free` | File slots remaining out of 256 batches and 128 reports. Each JSON entry consumes one slot, even if damaged or missing from the list of readable files. |
| `ptm_results_space_bytes`, `ptm_history_space_bytes` | Free bytes above the disk reserve on each destination filesystem. A new batch needs 96 KiB of headroom and a report needs 256 KiB. |
| `ptm_results_capacity_low`, `ptm_history_capacity_low` | Alert at 1. Check the warning in Studio health. A failed scan shows an unknown count and `NaN` in metrics. |
| `ptm_library_available_bytes` | Available GPU archive budget after the filesystem reserve and library limit. Unavailable in preview. |

The studio refreshes these estimates after storage operations and at the eight-second worker check. Monitoring reads the cached counts without opening player notes. A warning leaves the lobby, existing games and viewer readiness alone. The studio checks the actual limits again when saving. It never evicts a batch on its own. [Back up](backup.md) old results before removing any you want to keep.

## When results cannot be saved

`ptm_auto_results` shows whether this room will save full batches and its final reports. Watch `ptm_results_save_failed` for a failed write. Check disk space, the configured reserve and the 256-set results limit. Use `./ptm results` to review records. Delete only those you can afford to lose. A downloaded test ZIP excludes notes. A [private backup](backup.md) includes them.

At expiry, a failed final save closes player access and releases the seats. The studio keeps the unsaved reports and their checkpoints and blocks new rooms. Readiness drops and `ptm_unsaved_results` counts the held reports. Keep the studio running. Free space or delete an old set in **Results**. Choose **Retry saving**, run `./ptm save-end` or let the studio retry every 30 seconds. **Discard unsaved reports** requires confirmation and permanently removes the held returns.

`./ptm stop` and `./ptm suspend` refuse to interrupt a return or a creator operation such as saving a start, switching games, running tests or reviewing a saved game. Finish the operation or stop the test suite in the studio, then retry. Check the report count. In manual mode, save any reports you want to keep before a normal stop. A room with automatic batches refuses to stop if the final save fails.

With `--recover`, the studio records expiry before the final write. If you need to pause a blocked save, use `./ptm suspend`. Check for **expired, awaiting final save** in `./ptm recoveries`. Restart with the original configuration. The operator can reach the studio while viewer readiness stays down. The studio recreates no seats, retries the batch and clears the recovery record after success. A retry can reuse an identical batch if the process died just after writing it. Older releases cannot reopen this recovery format. Finish the save before rolling back.

If the recovery directory is also unwritable, the event **final recovery write failed** means the last durable record may still describe a playable room. Keep the studio running while repairing storage. After a crash, check the paused room and use `./ptm save-end` before sharing again. Without recovery, a signal allows only a best-effort final write and a forced exit can lose unsaved reports.

If the worker cannot restart, restore space for Results and [extract the last protected submissions](setup.md#recover-feedback-without-the-worker) while the studio is stopped. The next recovery of an expired room will reuse an identical saved batch. Keep the original session until you have verified the private results and decided whether to resume or discard the checkpoints.

Exercise the browser retry with `.venv/bin/python -m tools.collection_test --hardware --expiry`. Use `.venv/bin/python -m tools.restart_test --expiry` to interrupt a blocked save, restart the private studio, suspend and recover it on the GPU worker. Both commands use disposable state.

## Check the viewer site

In **Studio health**, choose **Check viewer site**. With HTTPS configured, you can also check from the play link or lobby dialog. The button uses the host's certificate trust and the configured viewer address. It never asks for an invite. Only one check runs at a time, with up to three checks per 30 seconds from the studio UI. A local pass only verifies a rehearsal on this computer.

Run `./ptm check-viewer --require-https` on the studio host after startup and before sharing a link. For a rehearsal with a separate loopback viewer port, omit `--require-https`. For a private certificate authority, pass its trusted CA bundle with `--ca-file FILE`. The command uses the running studio's configured address. It sends no credentials or cookies to the viewer site, takes no seat and rejects redirects.

Once the OBS scene is open, add `--require-stream-view` to check the private display connection as well. The command rechecks studio readiness after the viewer probe, includes `stream_views` in the result and exits with status 1 if the last connection has dropped.

Both host checks compare a public instance ID returned by the two health probes and read readiness. They verify the player, lobby and connection test pages, their response headers and the bytes of the studio's scripts and styles. They expect private routes to return 404 and confirm the WebSocket opens and rejects an anonymous message. If a file differs, purge stale caches and disable page injection or asset rewriting on the viewer origin.

The CLI prints JSON and exits 0 when ready, 1 when the site works but the studio is unavailable and 2 on a configuration or transport failure. Keep the `X-PTM-Instance` header intact on `/health`. It grants no access and rotates at startup.

### Check a viewer's device

Open **Studio health → Open viewer connection test** or visit `/check` on the viewer origin from a phone on mobile data. You can share this address with chat before creating a lobby. For example, a site at `https://play.example.com` has a test at `https://play.example.com/check`. Leave off any invitation fragment. A waiting viewer can also choose **Check my connection** in the lobby to open the test in a new tab.

Choose **Run check**. The browser reads `/ready`. If the studio is ready, the browser opens one WebSocket to `/api/live`, sends a fixed anonymous test string, checks the rejection reply and disconnects. The test never reads stored player tickets, drafts or invitations. It uses no pass, queue position or seat.

| Display | What to try |
| --- | --- |
| Studio unreachable | Check the connection and address. Verify the proxy sends `/ready` to the viewer listener. |
| Studio not ready | Let startup finish. Check the private health panel for worker or storage problems. |
| Live connection failed | Try a regular browser outside the chat app or another network. Check WebSocket forwarding if several devices fail. |
| Connection passed | Return to the lobby or use an invitation. The time includes opening the socket and receiving its first reply. It does not measure game response time or guarantee an available turn. |

Rehearse an actual playtest with a one-use pass from the intended network to check the game controls, pictures and handback.

## Checking repeat play

The lobby uses separate two-second limits per listener. It allows 500 availability checks, 100 previews and the greater of 100 entry requests or twice the combined seat and queue capacity. An entry request returns a temporary credential for the selected listing. The regular seat, queue and address checks still run at admission. Watch `ptm_lobby_requests_total` by `kind` (`poll`, `poster`, `enter`) and `result` (`allowed`, `limited`). These count requests with a valid waiting link. An allowed request can still encounter a full or closed room.

Run `.venv/bin/python -m tools.load_test --hardware` for a burst of 600 polls and 120 previews on a disposable local listener. The test then sends 72 viewers through the lobby, checks all eight games and 64 queue places, retries two reports after the first six are saved and verifies eight promotions. Run `.venv/bin/python -m tools.lobby_test --hardware` to check browser retries, a missing preview, link retention and revocation.

For a rehearsal with the queue and private results enabled, run `.venv/bin/python -m tools.soak --hardware --stream --rounds 32`. The next three players must accept their offers. They send two or three additional reports while the creator reviews the first group. The check alternates full batches with partial batches at close and verifies every saved note. It combines all batches and checks that the six repeated moves produced exactly six distinct fixtures, including the recorded start and return pixels. On success it removes the disposable studio's state.

For a longer session use `.venv/bin/python -m tools.soak --hardware --stream --rounds 64 --think-seconds 35`. This keeps a single OBS-compatible WebSocket open across every round and checks all four transitions through the grid, takeover, grid and idle view. The two monitors in each takeover must be identical. Each round also leaves the six player connections idle for 35 seconds, then checks that all three active and three waiting players kept their places. The test uses a loopback client. A real OBS installation and the public network need their own stream checks.

For queues with [timed offers](setup.md#controlling-admission), `ptm_awaiting_start` counts the seats reserved for someone to accept. These are included in `ptm_playing`. The counter `ptm_turn_offers_total` groups outcomes by `accepted`, `expired` or `released`. A high expiry rate might mean the start window is too short for your audience. Use `.venv/bin/python -m tools.turns_test --hardware` to exercise an unattended tab, a reload, a pass and an accepted turn in four browsers.

Run `.venv/bin/python -m tools.soak --hardware --rounds 12` from a development checkout with a prepared worker. The test uses a disposable studio, a protected room and a single lobby across rounds. Each round fills three seats and three queue places, checks refusal of a seventh arrival, resets invitations, reconnects everyone, sends concurrent duplicate input, submits three games and checks the next three starts. It also checks takeover, read-only results, socket revocation and worker inventory. Omit `--hardware` for a software rehearsal.

Results go to `.build/soak/soak.json`. Compare the studio's resident memory and open file counts **after** each room closes. This excludes guest RAM and worker processes. Use `ptm_receipts` for read-only result pages and `ptm_pending_returns` for submissions awaiting confirmation. The studio health panel and `./ptm health` expose the same counts.

**Pending cleanup** and `ptm_cleanup_pending` count detached copies or checkpoints awaiting confirmed removal. After a transient error the studio retries with increasing delays of up to one minute. If eight or more resources are pending in one session, the studio blocks new allocations for that session. Check worker reachability and logs. A changed network serial or unexpected ownership stops deletion. Verify the original worker and lease before resuming. Never remove a machine based on its name prefix alone.

## Replacing credentials

| Link at risk | Operator action | Effect |
| --- | --- | --- |
| Public invitation | `./ptm rotate` | Replaces the invitation, hides the listing and revokes unused passes. |
| Read-only OBS URL | `./ptm rekey wall` or **Stream view → Replace link** | Disconnects every old OBS source and returns to the grid. Use `./ptm wall` to get the replacement. |
| Creator URL | `./ptm rekey all` | Replaces the creator and OBS keys, closes the lobby, cancels passes, resets play links, hides the QR card and pauses arrivals. |

After a full reset use `./ptm link` from the trusted host and replace the OBS source. Inspect current players and returns before resuming admissions. The replacement command prints no credentials. Existing seat and queue tickets, submitted games and the private monitoring key remain valid. Remove unwanted players separately. A former credential cannot retrieve the replacements. A reset cannot undo actions already accepted or recover information someone has seen. If the host itself is compromised, isolate it before restoring service.

Run `.venv/bin/python -m tools.operations_test --hardware` to rehearse both resets and the clock controls on loopback. The exercise checks an open note editor, the active player, the queue, the old OBS scene and the replacement studio. It runs in its own disposable studio.

## If something goes wrong

| Situation | Operator response |
| --- | --- |
| Worker unavailable | Two consecutive failures or a stale inventory check stop new arrivals. Check the worker, disk and memory. Existing players can reconnect. The studio checks every eight seconds. |
| Vacant seat offline | The studio retries after 5, 15 and 45 seconds, then waits for an operator. Choose the circular arrow after resolving the problem. Only a verified starting image can be promoted. |
| Occupied game unavailable | Its player can restore the shared start. The studio leaves the occupied seat alone. For a broken source, use Restart. |
| Storage pressure | Pause joins. Check `./ptm saved`, `./ptm recoveries` and free disk. Preserve important runs. Remove only the copies you deliberately choose to discard. Allow working space in addition to the configured reserve. Other applications and independent studios can consume disk concurrently. |
| Room cleanup interrupted | Access is revoked first. The studio retries removal when the worker is reachable. Keep the state directory intact and use `./ptm clean` to reconcile abandoned leases after a restart. |
| Credential disclosed | Follow [Replacing credentials](#replacing-credentials) above. |

Keep the studio, worker API, metrics, private archives and OBS listener off the public network. The [viewer proxy](../deploy/Caddyfile) applies a small [request size limit](https://caddyserver.com/docs/caddyfile/directives/request_body), drops cookies and replaces the client address. The application checks the host and origin, rejects compressed inputs, bounds the open sockets and pending handshakes and authenticates the first socket message. Use a dedicated origin and network-level traffic limits appropriate for the stream. Review the [OWASP WebSocket guidance](https://cheatsheetseries.owasp.org/cheatsheets/WebSocket_Security_Cheat_Sheet.html) for your perimeter. Do not capture authorization headers, socket contents, metrics credentials or private request bodies in proxy logs.

## Checking the browser experience

Run `.venv/bin/python -m tools.motion_test` to measure Startrail in a desktop window and a phone-sized touch viewport. Add `--hardware` on a Virtax worker and `--engines chromium firefox webkit` to exercise all three Playwright engines. The report for each browser is under `.build/motion`. It records distinct canvas images observed on animation frames, their timing relative to input, and image bytes per move. Separate moves compare the canvas pixels with the guest’s monitor hashes and check that a delayed studio catches up. With WebP available, the test also breaks one decode and checks that PNG recovery preserves the exact turn and subsequent input. Actual presentation depends on the renderer, network, device and refresh rate.

To exercise the [camera and overlay probe](../tools/window_fixtures/scroll/map.js) from a checkout with the [web profile](windows.md#bring-a-browser-game), run the commands below. The display has a fixed reticle over a moving star chart. The test requires both scroll axes, packed corrections, an exact view after skipped updates and continued scrolling after PNG fallback.

```sh
./ptm wrap-game tools/window_fixtures/scroll .build/scroll --title "Star Chart" \
  --step-ms 950 --settle-ms 108 --startup-ms 1050
.venv/bin/python -m tools.motion_test --hardware --game .build/scroll --check-pan \
  --out .build/scroll-report --engines chromium firefox webkit
```

For a longer scroll, run `.venv/bin/python -m tools.camera_test --hardware` from a checkout with Caddy, OpenSSL, Chromium and the web profile. The test uses a temporary loopback HTTPS site, a 10 Mbps limit per direction per connection and 40 ms of delay each way. It closes the viewer socket after the first visible response of three moves. Each replacement socket must receive a single complete picture and subsequent scroll updates. The test compares moving pixels and the final position against the monitor. See `.build/camera.json` for timings. Omit `--hardware` for software replay.

To check whether a fast-moving window can still be returned, run `.venv/bin/python -m tools.window_journal` on Virtax. This separate test inspects the renderer after each of 16 long pans, captures the last position, removes the player and verifies the creator's next move. The report is in `.build/window-journal.json`.

For a full-size suite, run `.venv/bin/python -m tools.suite_test` in a development checkout with Chromium installed. It records a move on each of 64 native Startrail boards in software, stops a run, then reloads the browser during a complete run. It checks all 64 pairs of images, the first and last private notes, the unchanged OBS source and the ordering and privacy of the ZIP and JUnit downloads.

`make browser` runs the Chromium workflows in software. The compatibility check covers the studio, health dialog, lobby, play and queue, report drafts across a reload, review, results, test history and room closure. It also checks narrow screens down to 320 CSS pixels. The separate delivery test simulates a stalled join, an older HTTP reply arriving after a newer socket update and a suspended tab waking after a lost move acknowledgement. It delays the picture and the acknowledgement independently and verifies that the next move stays disabled until both have arrived.

If two tabs share a player seat, a move or restart in one invalidates a pending submission in the other. Close the note, check the new position and reopen the form to review your draft. The studio also checks that a delayed input still targets the same position and review. Leaving a review in a second tab prevents an old takeover move from reaching the live source.

To repeat those checks with Playwright's other browser engines and an optional [axe-core](https://github.com/dequelabs/axe-core) audit, run in a development checkout with the Linux browser libraries installed.

```sh
.venv/bin/python -m playwright install firefox webkit
npm install --prefix .build/a11y --no-save --ignore-scripts axe-core@4.14.1
.venv/bin/python -m tools.compatibility --engines chromium firefox webkit \
  --axe .build/a11y/node_modules/axe-core/axe.min.js
.venv/bin/python -m tools.delivery_test --browser firefox
.venv/bin/python -m tools.delivery_test --browser webkit
```

With Caddy and OpenSSL installed, add `.venv/bin/python -m tools.proxy_test --constrained --all-browsers`. The [device check](#check-a-viewers-device) runs over HTTPS and WSS in Chromium, Firefox and WebKit. Each starts with a test ticket and draft in tab storage. The drill checks that the page leaves both intact and sends only the anonymous WebSocket probe. The full player, handback and reconnect exercise runs in Chromium.

The report for each engine is under `.build/compatibility`. The audit library is only loaded by the test runner. Automated checks cannot establish accessibility conformance or replace testing with assistive technology and physical devices.
