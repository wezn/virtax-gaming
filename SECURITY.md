# Security and privacy

## Report a vulnerability

Use **Security → Report a vulnerability** on GitHub when available. If private reporting is unavailable, ask the maintainer for a private contact channel without posting details. Include the affected revision, backend and steps using a bundled example. Leave credentials, live links, player data and private archives out of the report.

## Run a private playtest

- Run trusted games only. A local preview runs under your account. A GPU guest can submit native work to the host driver. Use a dedicated development host and keep personal apps outside the guest.
- Keep the studio listener on loopback. Expose only the [viewer listener](docs/setup.md#4-invite-remote-viewers) through your HTTPS proxy.
- Treat URLs as credentials, including the part after `#`. Share only player or lobby invitations with the intended audience. Hide the address bar, QR codes and operator terminal when recording.
- If a studio or OBS link escapes, use `./ptm rekey --help` to replace access links. Rotate player invitations through room controls. A Gamecast desktop uses its own relay. Stop that relay to revoke access and create a fresh session.
- Keep `.local/`, `.build/`, environment files, VM snapshots, backups, private notes and raw logs out of Git and public bug reports. Review exports and recordings before publishing them.

See [operations](docs/operations.md) for controls and [backup and restore](docs/backup.md) for private state.
