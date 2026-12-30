# Installing a single-worker release

Run the studio under the same unprivileged account as the ARM64 GPU worker. The package contains the web client, compiled games, Python application, dependency lock and deployment tools. It does not contain credentials, private state or the Virtax installation.

## Before installing

Use a trusted build of the application on Linux with `/usr/bin/python3` 3.12 or 3.13, [uv](https://docs.astral.sh/uv/) and the [prepared GPU worker and Mesa archive](setup.md#2-prepare-the-real-worker). A local preview requires the Mesa runtime instead of the worker. Build for the CPU architecture, Linux libraries and OS version of the target. Run only trusted, offline games. A GPU guest can submit native work to your graphics driver. This service assumes a dedicated host and one operator.

From a clean, reviewed commit in the source checkout run the following.

```sh
make setup
make lint test
make package
make test-release
```

The build writes a versioned archive and checksum to `.build/releases`. Keep the checksum with a trusted record of the commit. Verify the digest against that record **before** extracting or executing the installer. A checksum shipped beside an archive detects corruption but cannot identify its publisher. Inspect `release.json` for the pinned worker revision, app commit and per-file SHA-256 digests. A dirty build is labeled `development`.

### Prepare an offline installation

Use `make package-offline` on a connected build host with the same Linux architecture, system Python minor version and compatible C libraries as the target. This produces an archive marked `offline-py312` or `offline-py313`. It includes the compatible runtime wheels, their embedded licenses and a list of exact package versions and hashes. It excludes the development tools. The builder checks the size and digest of every wheel against `uv.lock` and caches the verified files under `.build/runtime-wheels`.

To rebuild without fetching anything after the first build, run the following in the prepared checkout.

```sh
.venv/bin/python -m tools.package --with-wheels --no-download
.venv/bin/python -m tools.release_test --with-wheels --no-download
```

The target still needs system Python, uv, the graphics libraries and a prepared worker, including its guest image and Mesa archive for GPU mode. The installer always installs embedded wheels with the network index and uv cache disabled. It rejects a Python minor version mismatch, missing files, unlisted wheels or changed bytes. Use `/usr/bin/python3` for installation since that is also the installed launcher interpreter.

## First installation

New release archives unpack to `virtax-gaming/`. Existing installations can keep their original installation directory, `PTM_*` settings and `play-this-moment.service` unit name. Use the same root for an upgrade so the launcher can still find previous releases and saved games.

Run these commands in a private directory containing the chosen archive and its checksum. Set `ARTIFACT` to the exact filename printed by the build. Each extraction needs a fresh staging directory.

```sh
umask 077
APP="$HOME/.local/opt/virtax-gaming"
STAGE=$(mktemp -d)
sha256sum -c "$ARTIFACT.sha256"
tar -xzf "$ARTIFACT" -C "$STAGE"
SRC="$STAGE/virtax-gaming"
cp "$SRC/deploy/studio.toml" "$STAGE/studio.toml"
"${EDITOR:-vi}" "$STAGE/studio.toml"
/usr/bin/python3 "$SRC/deploy/install.py" --root "$APP" --config "$STAGE/studio.toml"
"$APP/ptm" version
"$APP/ptm" preflight
```

Choose an absolute, dedicated path without symlinks or spaces. An existing empty directory must be owned by you and have mode 0700. The installer creates one environment per release using locked runtime wheels. The smaller `make package` archive needs access to the wheel index or a warm uv cache. Add `--offline` to require local wheels. The installer never enables a service or changes the worker.

Keep all settings in `$APP/studio.toml`. Unknown and missing fields are errors. Set `game` to `"neon-quay"`, `"startrail"` or the full path of a trusted [kit build](../sdk/README.md). Keep the build immutable during a playtest. Set `backend = "preview"` for a local software rehearsal. Configure the worker and Mesa paths before using `"gpu"`. Both listeners stay on loopback. To begin, leave `viewer_url` empty and `max_per_ip` at zero. See [settings and host sizing](setup.md#launch-on-virtax) for limits.

To [switch between trusted builds](setup.md#switch-games-between-rounds) during a stream, optionally set `extra_games = ["/path/to/build-a", "/path/to/build-b"]` in the profile. The installed games and selected default are always included. Existing profiles without this field work unchanged.

For a new build during a stream use `"$APP/ptm" stage-game /absolute/path/to/build`. The [private staged copy](setup.md#stage-a-build-while-streaming) stays in the installed state directory across upgrades. Keep the same studio port to see it. Before reverting to a version that predates staging, finish protected rooms that depend on a staged build.

Use `ready_seconds = 30` if you want to [skip unattended queue spots](setup.md#controlling-admission). Existing profiles without this setting keep automatic handoffs. Before rolling back to an older launcher that predates this setting, remove the line from its profile.

Run `"$APP/ptm" start` in the foreground for the first launch. Open the private studio URL from that terminal. For a first test, choose **Try as player**, make a move, send the run and choose **Back to studio → Take over my run**. End the room after reviewing it.

For a second test from another browser, set `APP` in a second terminal and run the following commands.

```sh
"$APP/ptm" health
"$APP/ptm" check-viewer
"$APP/ptm" link
"$APP/ptm" wall
"$APP/ptm" pass
```

The last three commands print credentials. Keep the first two links private. Use the single-use pass in a separate browser. Send a run, take it over in the studio and end the room. Run `"$APP/ptm" stop` to release the running game. If a GPU room must survive, use `"$APP/ptm" suspend` with `recover = true`.

## Run as a user service

The template expects a working Linux user service manager and a running GPU worker for the hardware backend. Check startup ordering and the worker's unit name on your host. Configure the user session to stay available for the full playtest. The operator decides whether to enable automatic startup on login.

```sh
systemd-analyze --user verify "$(realpath "$APP/play-this-moment.service")"
mkdir -p "$HOME/.config/systemd/user"
install -m 0600 "$APP/play-this-moment.service" "$HOME/.config/systemd/user/play-this-moment.service"
systemctl --user daemon-reload
systemctl --user start play-this-moment.service
"$APP/ptm" health
```

The [service](https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html) reconciles abandoned resources before checking configuration and the [budget for the chosen seat count](setup.md#launch-on-virtax). It waits for the initial capture and worker probe, then signals readiness. The watchdog checks event-loop responsiveness. Use [readiness and private metrics](operations.md) to monitor actual game availability. Inspect `journalctl --user -u play-this-moment.service` for failures. Repeated failures are limited to four starts per five minutes. Correct the cause before resetting a failed unit.

To check the hardware separately while the studio is stopped, run `"$APP/ptm" doctor` and `"$APP/ptm" prove`. The proof exercises the included Neon Quay game and writes its screenshots, portable test and checksums to `$APP/state/proof`. Use `--out DIRECTORY` to keep a separate copy. Keep generated files outside the installed release tree.

Use `systemctl --user stop play-this-moment.service` for maintenance. With recovery enabled, SIGTERM preserves the original shared moment and submitted games. Recovery uses the same worker, port and game bytes. The next launch mints fresh links and reopens with new arrivals paused and passes required. Players' unsubmitted progress and positions in line are lost. Ending a room in the studio or using `ptm stop` intentionally clears its protection. See [protected rooms](setup.md#protect-a-room-during-an-interruption).

## Invite external players

Use the [stream checklist](stream.md) for a private rehearsal before sharing a lobby link with chat.

Choose your dedicated HTTPS hostname, set `viewer_url` to the exact origin and configure the [Caddy site](../deploy/Caddyfile) as described in [Remote viewers](setup.md#4-invite-remote-viewers). Forward only `viewer_port`. Configure ingress traffic limits, TLS, DNS and logging on your perimeter. For a direct connection through this proxy, set `max_per_ip` if you need it. Keep the worker API, studio, metrics, SSH and OBS controls private.

Before posting a link, open [the connection test](operations.md#check-a-viewers-device) at `/check` from the external network. Verify that `/studio`, `/wall`, `/api/ops` and `/metrics` return 404 on that origin. Claim a test pass through the actual platform, try an input, reload and submit a note. Confirm the creator can take over and the broadcast hides the note. Close that room and generate new links for the stream.

## Upgrade and rollback

Check `"$APP/ptm" recoveries` before changing versions. Finish any **expired, awaiting final save** entry with the current release. Older releases cannot load that record or manage [saved test history](replay.md#compare-saved-reports). Keep a [verified backup](backup.md) and the release that wrote it.

1. End the room or suspend it. Stop the service. If you have saved games or results, [back them up and verify the copy](backup.md). Keep a separate private backup of `studio.toml`. A protected room also depends on the local recovery journal and live worker restore points. Use **Keep run** for a separate archive pair.
2. Verify and extract the next archive in a new private directory as above. Run `/usr/bin/python3 "$SRC/deploy/install.py" --root "$APP"`. The existing settings and monitoring key remain in place. A live studio holds an activation lock. The installer checks the configuration and any protected game build before atomically switching `current`.
3. Repeat the user service installation commands to pick up any unit changes. Confirm `ptm version` and `ptm health`. Use `ptm check-viewer --require-https` for a [remote viewer site](operations.md#check-the-viewer-site). Check saves and reconnect with fresh links.
4. To revert, stop the service and run `"$APP/ptm" rollback`. The launcher verifies the previous release and switches back. Reinstall its unit and repeat the readiness check. The private state directory stays in place. Retain the previous release and a compatible settings backup until the new version is proven.

An interrupted installer may leave an incomplete inactive directory. Preserve the current and previous releases. If verification fails on retry, inspect the exact inactive directory in `$APP/releases` and move it aside before reinstalling. Never remove the shared state directory to retry an install.

### Test with a previous release

Keep the previous offline archive and its trusted digest. On a matching development host with the new release's wheels already cached, exercise the actual version change in an isolated installation. This starts and stops four private studios on temporary ports. It does not switch the installed service.

```sh
.venv/bin/python -m tools.upgrade_test "$PREVIOUS_ARCHIVE" --sha256 "$TRUSTED_SHA256" --hardware
```

The test uses the previous installer, stages a build, returns a game, backs up results, installs the current checkout, rolls back and upgrades again. It verifies that saved test data, exported ZIP and JUnit files, settings and monitoring credentials survive. On hardware it also checks a protected room in each direction, extracts feedback from the older record, verifies a saved VM pair and reopens a named start after reactivation. See `.build/upgrade-test/upgrade.json` for the result. Omit `--hardware` for software rehearsal without protected rooms or VM archives.

For the first Virtax Gaming release, use a trusted 0.6.1 archive as the previous release. The upgrade check accepts both the old `play-this-moment/` archive root and the new `virtax-gaming/` root. End any practice session before switching versions.

For older installations, 0.4.0 cannot use a 0.5.0 named start or test report. Leave those files in place and manage them after returning to the newer release. A previously saved ZIP or JUnit export stays readable separately. Complete any pending final save before switching releases.

Before rolling back to 0.4.0, retire a [kept lobby](setup.md#pin-one-link-for-the-stream) with `"$APP/ptm" close-lobby` while running 0.5.0. If the service is already stopped, use `"$APP/ptm" close-lobby --offline`. The older release ignores that file. Leaving it in place can reactivate the old waiting link the next time 0.5.0 starts on the same port and viewer origin.

## Rehearse a failure

Run `.venv/bin/python -m tools.release_test --with-wheels --systemd --hardware` from the development checkout. The rehearsal installs into a private directory with an empty package cache, rejects a modified wheel, a changed document and a bad configuration, upgrades and rolls back. It joins the game as a player, sends a return, restores its results from backup and compares the exported tests. It then kills the disposable service process and checks that the supervisor recovers the shared game, submitted frame and private note with fresh credentials. It removes its test installation on success.

Omit `--hardware` for a software rehearsal. Software rooms end on restart and saved results persist. Omit `--systemd` to skip the user manager and crash test. Omit `--with-wheels` to test the smaller archive with a warm uv cache. No unit is enabled. The report is `.build/release-test/release.json`.
