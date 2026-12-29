# From viewer report to regression test

Use **Replay moves** to check a route on an independent copy of its captured starting point. Use **Keep run** for later interactive investigation on your GPU worker. To test another build in a fresh process, use **Download replay test** on a compatible [game kit](../sdk/README.md) return. The creator can also download it from a reopened save with replay support.

## Check a downloaded test

Start with the included Startrail example. Run these from the application checkout after `make setup`. In a packaged installation, choose the game and fixture under `$APP/current` and use `"$APP/ptm"` as the command.

```sh
./ptm check examples/startrail/tests/center.json --game .build/startrail --preview
./ptm suite examples/startrail/tests --game .build/startrail --preview --junit .build/results.xml
```

The sample moves Right before sharing. The player then moves Up, Right, Down and Right. The test expects a score of one at the center of the board and the game to be ready for another move. Run your downloaded file the same way. Omit `--preview` to perform a new GPU boot for each case.

```sh
./ptm check reports/route.json --game /absolute/path/to/reviewed/build
./ptm suite reports --game /absolute/path/to/reviewed/build --junit .build/hardware.xml
```

**Choose the executable yourself.** A test is JSON data. It cannot select a program, worker command, environment variable or asset path. Preview executes the trusted game as your user. A GPU game can submit native graphics work to the host. Run only reviewed builds. The file includes the game variant and actions, which can reveal puzzle solutions. It excludes credentials, player notes, VM memory and executable code.

## What a result means

The runner initializes the declared variant and applies the creator's setup moves. The score, phase, move count and game fingerprint must match the shared observation before testing the route. It checks a consecutive input at each turn. A build with different code bytes may still pass. The JSON result includes `same_build` for this reason.

| Exit | Meaning |
| --- | --- |
| `0` | Every selected assertion passed. |
| `1` | A test ran and the observed result failed an assertion. |
| `2` | A test could not run reliably, including invalid data, an incompatible starting position, a game ending before the recorded route finished or a worker error. |

`suite` reads 1–64 ordinary `*.json` files in one directory in sorted order or the ZIP produced by **Download tests**. It reads the ZIP in memory without extracting files. It continues after individual failures and reports the counts of passed, failed and errored cases. Any error takes precedence in the exit code. Use one game per directory. Keep downloaded input traces outside it. `--junit REPORT.xml` writes an XML report for a single test or a suite. Standard output contains JSON and diagnostic logs go to standard error.

## Saving playtest results

Open **Results** beside **Returned runs** in the studio. Choose **Save reports** before dismissing a return, or **Save and end** to save the current batch and close the room together. The private record contains the current reports, player aliases, notes, challenge, build ID, inputs, expected observations and any completed checks. It also records how many people joined and how many runs started at the time of saving. Runs include retries. A manual save does not subscribe to later reports. Save again to record a changed set. Repeating a save with identical data reuses the existing record.

You can search saved playtests by game, challenge, build or ID after restarting. A record can outlive its live room, playable archives and the game build. It contains no guest files or memory. For an interactive review after a restart, also select **Keep run** in the GPU studio.

For longer sessions, use **Results → Save and clear returns**. Check the count before confirming. This saves and verifies the selected batch, then releases those playable copies so another six returns can arrive. The room stays open. Use **Keep run** first for any GPU return you want to play again. If the reports changed before confirmation, review the current list and try again. A return submitted while the save is in progress waits for the next batch. If saving or checking the file fails, the live returns stay available.

### Find a player's report

In **Results → Find feedback**, search private notes, player aliases, moves, game titles, challenges, build IDs or batch IDs. Each word must match the same report. Choose **With notes** or filter by the verification result recorded at save time. Sort by the number of matching reports or the most recent submission.

Reports with the exact same exported test appear together. Two people hitting the same bug still have two notes. If the same submission appears in multiple saves, the newest saved copy counts once. Different builds, paths or frame hashes stay separate. Open a match to see the relevant notes and use **Open playtest** for the full batch. **Download test** gives you one JSON file with no player aliases or notes. **Download trace** means the game has no portable replay contract.

This view loads the saved feedback into the private studio tab only when you open it. Search text stays in the browser. Reopen the view to pick up new batches or changes made in another tab. There is no separate search database to back up or delete. Keep this screen off stream.

### Automatic batches

Choose **Results → Set up automatic batches → Turn on** to save every six returns and the remaining reports at room close or expiry. This setting starts off in each new room. It only affects the current playtest. With [room recovery](setup.md#protect-a-room-during-an-interruption) enabled, the same room retains its setting across interruptions.

**Keep run** preserves a playable game. Do this before its batch fills. An open review delays a full batch until you return to the studio. It cannot extend the room timer. Previously saved games stay in the library. Results keep test data and notes only.

The terminal offers the same controls. Use `./ptm auto-results on` to opt in or `./ptm auto-results off` to return to manual saves. With at least one report, `./ptm save-end` verifies the current batch and prints its ID after closing the room. A submission arriving before confirmation can change the selection. Check the reports and retry.

After a failed automatic save the studio keeps the returns. It retries a full inbox every 30 seconds while the room is live. If the last save fails at expiry, player access ends and the studio holds the reports privately for [recovery](operations.md#when-results-cannot-be-saved). In manual mode, an unsuccessful **Save and end** leaves an active room open on its original timer. Retry before it expires.

### Combine batches

Open **Results**, select a saved playtest and choose **Combine batches**. Select other batches from the same recorded game build and choose **Review suite**. The summary shows how many reports and distinct runnable tests you have. Use **Change selection** to adjust the list, **Download tests** for a ZIP, or **Run tests** between rooms. You can test a compatible newer build even though all the recordings must come from one build.

You can select up to 64 batches with up to 64 distinct tests in total. The selection is temporary. Each original batch stays in Results. If you saved a report manually before an automatic save, it counts once. If two players submitted identical fixtures, including their recorded images, both reports point to the same test. The order you select the batches in does not affect the ZIP or test numbers. A missing, damaged or incompatible batch stops the whole selection before any game starts. Input-only traces need their original start and cannot be combined into a runnable suite.

In a test report, choose **Player reports** to review the corresponding moves, challenges and player notes. This view is private to the creator. The notes stay in the original batches. Removing any selected batch clears the studio's report for that suite. A **Keep run** archive has a separate lifetime.

### Exporting test cases

Use **Download tests** to export distinct JSON cases. If two people submit the same exact case, both reports remain visible with the same test number. Their notes, aliases, the challenge and private studio metadata stay out of the ZIP. The game state and inputs can reveal unreleased mechanics. Review before sharing. Games without the replay contract offer **Download traces** for inspection only.

The following commands list result sets and export one without opening a browser. Replace `RESULT_ID` with the ID shown on your machine. Choose a new output filename each time. Use `--test N` to extract only the numbered case shown in the batch or combined suite. Numbering starts at 1.

```sh
./ptm results
./ptm export-results RESULT_ID playtest.zip
./ptm export-results RESULT_ID one-case.json --test 1
# To export several batches as one suite, repeat --include with each additional ID
./ptm export-results FIRST_ID stream.zip --include SECOND_ID --include THIRD_ID
# Neon Quay
./ptm suite playtest.zip --preview --junit .build/neon.xml
# For an exported Startrail playtest
./ptm suite playtest.zip --game .build/startrail --preview --junit .build/board.xml
```

The studio holds up to 256 immutable sets under `$PTM_STATE_DIR/results`. Each record is at most 96 KiB. Saving respects the free-space reserve. No record is automatically evicted. Use **Delete** from the chosen set or `./ptm forget-results RESULT_ID` to permanently remove it. Other sets, live reports, VM pairs and exported files have separate lifetimes.

Game-state checks are portable across renderers when the game is deterministic. Mesa software rendering and the GPU can produce different pixels for the same state. The runner reports `initial_frame_equal` and `frame_equal` for each kit case. Add `--strict-pixels` to require both exact full-resolution display hashes as well. This is useful for visual regression on a fixed renderer. Live snapshot restores always check the full display.

## Run saved tests in the studio

End the live room and close any saved review. Choose **Results**, open a saved playtest and select **Run tests**. You can test either included game, a build approved at launch or a [build staged during the stream](setup.md#stage-a-build-while-streaming). When there is a choice, check the build ID before confirming. The selected game must match the recorded title, buttons and replay contract. Trace-only results still require the original snapshots.

Each distinct case runs in a fresh game with the same assertions as `./ptm suite`. Neon Quay replays the original move and checks all 19 power settings with the patch. For kit games, select **Require identical start and return pixels** to treat either changed image as a failure. Leave it clear to compare game state across renderers.

The creator's game and undo point stay in place. OBS continues showing the current game. You can share again once testing finishes. **Stop after this test** lets the current game finish and skips any remaining cases. If the worker becomes unavailable, check **Studio health** before retrying.

Open **Results → View last test run** to revisit the report after a browser reload. A completed run offers **Download JUnit** and **Save report**. Its test numbers match the files in **Download tests** even when failures move to the top. A stopped suite has neither option. Another run, a game switch, deletion of that playtest or a studio restart clears the in-memory report.

## Compare saved reports

1. Run the playtest on a known build and choose **Save report**. This keeps the completed outcomes on the host.
2. Choose **Rerun tests**, select the next build and keep the same image requirements. Save the second report.
3. Under **Results → Test history**, open the second report, select the earlier one and choose **Compare**. A previously passing case that now fails counts as newly failing. A failure that now passes counts as fixed. If either run had an error for a case, the comparison excludes that case from those counts.

Reports must use the same recorded build, the same backend (software or Virtax GPU) and the same strict pixel setting. The studio matches the complete set of distinct fixtures by content, including variant, moves, expected values and image hashes. Order and repeated submissions can differ. When reviewing a change, **Player reports** always opens feedback from the report currently on screen.

The host keeps up to 128 saved reports, each at most 256 KiB, under `results/checks` in private state. They include build IDs, timing, assertions and observed game state. They exclude names, notes, prompts, links, VM images and complete replay fixtures. Save the original playtests for reruns and feedback. Deleting those batches leaves the saved outcomes, comparisons and JUnit available. Delete a report separately to remove it from history. [Backups](backup.md) include both stores.

The same actions work on the host. Only `save-check` needs a running studio. Supply its optional run ID from `./ptm status` to reject a newer run. For the other commands use the saved IDs from history.

```sh
./ptm save-check
./ptm history
./ptm compare-check CURRENT_ID REFERENCE_ID
./ptm export-check CURRENT_ID current.xml
./ptm forget-check REFERENCE_ID
```

`compare-check` prints both summaries and the previous and current status of each case as JSON. Use `./ptm suite` for an automated pass or fail exit code.

## Change the assertion after a fix

The [example fixture](../examples/startrail/tests/center.json) uses `moment.replay/v1`. The `observed` object records what happened during the original run. The `expect` object contains the assertions for the build under test. To check a new rule, edit only `expect` in a copy and keep one or more of `score`, `outcome` and `field`. The following checks score and phase while permitting a changed fingerprint.

```json
{
  "expect": { "score": 1, "outcome": "ready" }
}
```

Valid phases are `ready`, `won` and `over`. Score is a signed 32-bit integer. The field is a 16-character lowercase hexadecimal observation. Moves refer to one-based control indices in the manifest. The file must match the title and control order and stay within 8 KiB, 12 setup turns and 16 player turns. For a new game or changed starting position, capture and review a new case.

The older `moment.inputs/v1` file contains only the player's move trace from a captured position. A game with additional uncontrolled randomness may require the original saved VM pair. Use **Download inputs** for that diagnostic record. Never assume the file can reconstruct missing game state.

## Verify your integration before a stream

```sh
./ptm certify .build/startrail --preview --setup 3 --moves 2,3,4,3 --out .build/new-route.json
./ptm check .build/new-route.json --game .build/startrail --preview --strict-pixels
```

`certify` starts the source, applies optional setup, captures a moment, restores one game per control, exercises a player route and verifies a continuation of the returned snapshot. It checks that the source is unchanged. If the game declares `variant-v1`, it also exercises a separate fresh process and checks both original images. `--out` writes a new file only after this succeeds. Without `--moves` the command tries the declared controls in order until the game ends. For meaningful coverage supply a representative route, including your longest supported path. Rehearse on the intended GPU worker before going live.

## Neon Quay

Neon Quay uses its own `neon-quay.gate/v1` fixture with the assertion `locked_gate_blocks_dash`. Omit `--game` for this format. Choose `--rule original` to see the bypass fail the test, `--rule patched` to check the replacement or `--rule compare` for both. Compare uses the patched result for the exit code. It verifies the recorded original observation and checks the patch across all 19 available power settings.
