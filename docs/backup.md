# Back up saved games and results

Use a private, encrypted disk with enough free space for a complete copy. Keep a second copy on independent storage. VM archives include guest memory, disks, game assets and the player's note. Restore only trusted backups made by the studio operator. A checksum detects changes and does not prove who made a file.

| Data | Included |
| --- | --- |
| Both VM checkpoints, the report, status, label and metadata for each **Keep run** | Yes |
| One VM checkpoint, private name and monitor image for each [saved start](setup.md#save-a-start-before-the-stream) | Yes |
| Every saved **Results** collection, including private notes and test inputs | Yes |
| [Saved test reports](replay.md#compare-saved-reports), including outcomes and JUnit data | Yes |
| Unsaved studio test reports and partially completed suites | No |
| Live or suspended rooms, unsubmitted games, temporary worker resources and leases | No |
| Studio, player, OBS and kept lobby links, metrics credentials, proxy settings and worker profile | No |
| Release, staged builds, other games, SDK sources, configuration and exported fixtures outside these stores | No |

Keep a compatible release, trusted game build, worker and settings separately. A suspended room depends on the original worker volume. Use **Keep run** for returns that need to survive loss of that volume. For a small portable test use [Results](replay.md#saving-playtest-results).

Before backup, use [recover-results](setup.md#recover-feedback-without-the-worker) to copy submissions from a stopped protected room into Results. This works even if the worker volume is offline. Only the resulting private batch is included in the backup.

## Make a copy

In a checkout, use the same absolute `PTM_STATE_DIR` used by the studio. For an installation, replace `./ptm` with `"$APP/ptm"`. The installed launcher chooses its own state directory. Choose an existing parent directory outside the state tree and a new name for each backup.

```sh
umask 077
SNAPSHOT="/mnt/private/ptm-$(date -u +%Y%m%dT%H%M%SZ)"
./ptm backup "$SNAPSHOT"
./ptm verify-backup "$SNAPSHOT"
```

The commands print JSON counts, total payload bytes and a metadata digest. Keep the digest with the independent copy. Verify it again after copying. Preserve ownership and private modes when transferring files. An empty library with no saved results returns an error so a misconfigured state path cannot silently produce an empty backup.

For a quick copy of private results and test history after a stream, use `./ptm backup "$SNAPSHOT" --results-only` with a fresh destination. It skips the VM library and its locks. This saves player notes, test inputs and reports. It cannot restore a running game. Keep a separate full backup for named starts and playable returns.

A backup holds read locks during copying. Avoid saving, editing or deleting items during that window. Active gameplay can continue. The command checks space, streams and hashes each file, rereads the staged copy, then renames the directory into place. If a lock is busy or a check fails, fix the issue and retry. The studio never rotates or deletes old backups. A forced power loss can leave an incomplete hidden `.ptm-backup-*` directory beside the chosen destination. Use only a completed directory with a valid manifest.

## Recover

Stop studios using the destination first. Run under the account that will own the data. On a replacement host, prepare a compatible worker, installation and fresh credentials before reopening a game. A dry run checks the entire backup including both snapshots, destination conflicts, available space, library budget and result count. It creates no state files.

```sh
./ptm restore "$SNAPSHOT" --dry-run
./ptm restore "$SNAPSHOT"
./ptm saved
./ptm results
./ptm history
```

The output gives `new_runs`, `new_result_sets`, `new_checks` and `new_bytes`. The counts `runs` and `new_runs` cover all library items. The counts `saved_starts` and `new_starts` show how many of those are single starting positions. The counts `checks` and `new_checks` cover test reports. Use a release with test history support to restore backups containing a `checks` directory. Older backups without one remain readable.

### Recover one item

Use `verify-backup --list` to see exact IDs, dates and the batches referenced by each test report. The listing omits aliases, labels, prompts and notes. Supply the original `metadata_sha256` value from your independent record as `DIGEST` to check that you have the intended snapshot.

```sh
./ptm verify-backup "$SNAPSHOT" --sha256 "$DIGEST" --list
./ptm restore "$SNAPSHOT" --sha256 "$DIGEST" --check "$CHECK_ID" --dry-run
./ptm restore "$SNAPSHOT" --sha256 "$DIGEST" --check "$CHECK_ID"
```

- `--check ID` restores only the test report. To recover the inputs and private notes too, add `--result ID` for each listed batch you want. A batch may have been deleted before the backup.
- `--run ID` restores a kept game or a named start. Repeat or combine the three ID options to choose multiple items.
- `--results-only` restores all batches and test history. Use it alone, without ID options.

Every restore verifies the entire source backup, including unselected items. Only selected stores on the destination are locked. Check the `selected_*` counts for the selection and the `new_*` counts for how much will be added after skipping identical files. Unknown IDs, digest mismatches and damaged backup contents stop the restore before any destination files are written.

Existing byte-identical items are skipped. If any matching ID has different content, including a changed label, the command stops before publishing new items. Recover into a fresh state directory to keep both versions. The tool never replaces a conflicting saved game. Each library item is verified in staging and published as a unit. Each result and each test report is written atomically. If a crash occurs between publications, rerun the same restore to add just the missing items. Incomplete VM staging directories can be removed by `ptm clean` after checking [worker recovery](setup.md#protect-a-room-during-an-interruption).

Check at least one run with `./ptm verify ID`, then use `./ptm review ID` to compare the original start, the return and the next move. Check a result with `./ptm export-results RESULT_ID restored.zip` and [run the suite](replay.md). Newer saves have archive checksums from the time they were saved. `legacy_runs` counts older pairs with only a length check at backup time. Backups hash their current bytes, so those pairs still need a manual review.

## Rehearse on a disposable studio

```sh
.venv/bin/python -m tools.backup_test --hardware
```

This creates a fresh Startrail game, saves the feedback, both VM snapshots and a strict test report, shuts down the studio and backs them up. It makes the original state unavailable, restores twice into a different directory and compares the JUnit bytes. It opens the game, checks three full monitor hashes and runs a restored test on a new GPU guest, then removes its disposable data. Keep space for three copies of a pair plus live guest disks. Omit `--hardware` for a software drill covering results and test history. The summary in `.build/backup-test/backup.json` contains no game files, notes or keys.
