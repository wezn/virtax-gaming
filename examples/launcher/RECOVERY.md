# Recovering a flight

Choose **Resume** for the VM that still holds the game. If the host enables
[account saves](ACCOUNTS.md#save-a-slipstream-flight), **Save flight** records
a Slipstream race on disk and keeps that VM paused. **End session** discards
unsaved changes. **Save and release** frees the slot after verifying the
saved flight and the current pause. **Load saved flight** starts a separate,
verified copy when the original VM is gone. **Play** still opens a new game.

## What survives

| State | What it contains | When the game can recover |
| --- | --- | --- |
| Clean start | A trusted, unplayed opening. Slipstream includes guest RAM, disk, devices and a VirGL scanout. Range starts a fresh kernel from a prepared volume. | Starts a new game. Zero score on a new welcome screen counts as lost progress. |
| Paused VM | The same guest, its process memory and private disk changes. The spare encoder can exit independently. | Survives losing a viewer or the library process while the VM unit stays alive. Consumes a VM slot and RAM. |
| Saved flight | One validated tick of game state in the owner's private slot. | Survives loss of the VM service and worker. Requires the same player, title, game binary, course and slot. |
| Full live checkpoint | A point taken **after** play with the guest disk, RAM, CPU, devices, display and graphics journal needed to reconstruct that running system. | Depends on capture and replay support across the entire machine. See the [disk hibernation experiment](HIBERNATION.md). Save flight exports only the simulation tick. |

The guest never receives a player ID. The library authenticates the player
and reads a fixed-size record. It verifies the guest executable and course,
checks the import receipt and checks the state again at attachment. It
discards the clean video opener on import. The guest holds the race clock
until the encoder produces the first picture of the saved tick. The saved
data contains no profile files, browser sessions or store credentials.

## Failure matrix

Measured on 1 January 2027 using GB10, Ubuntu ARM64, local Chromium and 720p60 AV1. Each test uses a
synthetic invited player and a temporary account library. For an exact
restore, all 64 bytes must match, including the private 128-bit marker and
the floating-point position and velocity. The first painted video frame
must also report the saved hit mask, gate count and elapsed milliseconds.
A synthetic Space press must turn on boost in a later picture, and release
must turn it back off. Times start at the action that opens the viewer,
including Move confirmation, and end at the canvas draw. They exclude
physical display and controller latency. No markers or frames are retained
in the report.

The measurements below follow one flight. The player moves between tests.
Each row checks the state frozen for that event. Positions in the table
are rounded for readability. The test compares them without rounding.

| Event | Recovery | Hits / gates | Position (x, y, z) | Picture | Control |
| --- | --- | --- | --- | --- | --- |
| Refresh while paused | Same VM | 1 / 1 | 1.335816, 5, 68.993568 | 30 ms | 60 ms |
| Reconstruct player server and reopen its database | Same VM | 1 / 1 | 1.507843, 5, 77.134636 | 25 ms | 57 ms |
| Browser refresh while playing | Same VM | 1 / 1 | 1.516337, 5, 82.737762 | 311 ms | 343 ms |
| Move to another signed-in browser | Same VM | 1 / 1 | 1.517654, 5, 101.938576 | 507 ms | 537 ms |
| Spare encoder expired after 60.46 s | Same VM, new encoder | 1 / 1 | 1.517655, 5, 109.621368 | 343 ms | 368 ms |
| Save, stop disposable service and launch a fresh worker | Load from disk | 1 / 2 | 1.517655, 5, 116.745621 | 2,907 ms | 2,946 ms |

Before stopping its disposable service, the test verifies the disk record
against the live guest and checks the owner, session and paused phase.
The old service cgroup must disappear. The replacement must have a
different session ID, keep the original marker and advance from the
saved position on input. End followed by ordinary Play gives a new
marker and leaves the last save intact. No host was rebooted.

In a separate run we terminated a disposable player server process
during play. The guest paused on disconnect. Another process opened
the same test account database and found the original VM. The recovered
flight matched all 64 bytes, with 1 hit through 1 gate at
(1.9445170164108276, 5, 80.54285430908203). Its first picture took
30.2 ms and boost appeared at 60.1 ms from Resume. The original table
used server objects recreated inside one process. The current
`--matrix` test reconnects through a separate player server and
terminates that test process during play. Look for `process_loss` in
the report for the subsequent Resume. The provider, browser and VM
service keep running through the test.

With the private boot mapping, `--matrix --preload` recovered 1 hit
through 1 gate at (1.2991193532943726, 5, 84.02430725097656) after the
player server died. Resume took 182 ms to picture and 212 ms to boost.
Later in the same flight the spare encoder expired after 60.31 s. Resume
then took 412 ms and 441 ms. Finally the test saved 1 hit through 2
gates at (1.299962043762207, 5, 123.54895782470703) and stopped the VM
service. The replacement took 2,014 ms to prepare. Loading the save
took another 61 ms to picture and 90 ms to boost. All three receipts
matched, including the original marker.

The same command was repeated on main after #86 and passed every step.
Resume after the killed server took 173 / 203 ms to picture and control.
A device transfer took 496 / 526 ms, and a resume after the encoder
expired at 60.32 s took 417 / 454 ms. A fresh prepared worker loaded
1 hit through 2 gates in 52 / 84 ms.

`--race` also passed once on a real guest with the private boot mapping.
The damaged newer revision was refused. Two browsers then tried to load
the verified backup at 1 hit and (1.2869768142700195, 5,
76.08655548095703). One attached, with the picture at 58 ms and boost at
87 ms on the prepared VM. The other was offered **Move here**. Saving
again left two intact copies.

### Comparison with the previous launcher

On main at `625ae6f`, a matched run kept 1 hit across a refresh. The first
picture took 31 ms and boost showed at 60 ms. After stopping the unit,
the next Play took 2,496 ms to show a picture and 2,520 ms to show boost.
It returned **zero gates and zero elapsed time**, a failed restore.

Both runs with saving enabled restored the exact flight in a fresh worker.
The first took 2,986 ms to picture and 3,010 ms to control. The second
is in the table. These are individual local trials with separate clean
starts. Larger samples would be needed for latency targets. All seven
files in the clean start had identical checksums and modification times
before and after the extended test.

The second paused service was charged 1,266 MiB, including 297 MiB of
anonymous memory and 950 MiB of shared memory on tmpfs. Saving alone
leaves that charge in place. Stopping the test service removed the VM,
its scratch storage and its cgroup. The charge includes the worker and
host video processes. It does not measure a change in whole-host free RAM.

### Twenty repeated restores

A later series ran 20 real save and restore trials on GB10 at 720p60. Each
trial flew through a gate, saved, stopped the VM service and loaded the
flight into a new worker. All 20 returned the same 64 bytes, including
score, position and a private marker. Each interrupted batch checked that
its own markers were distinct.

The table compares the launcher before #73 with that change, using the same
worker, game and course. Times run from the Load click in Chromium.

| Replacement VM | Codec | Before, picture / control | With #73, picture / control | Trials |
| --- | --- | --- | --- | --- |
| Prepared | AV1 | 467 / 496 ms | 56 / 85 ms | 2 and 3 |
| Prepared | H.264 | 473 / 502 ms | 56 / 85 ms | 2 and 3 |
| Started on click | AV1 | 2,870 / 2,897 ms | 2,508 / 2,537 ms | 2 and 3 |
| Started on click | H.264 | 2,966 / 2,998 ms | 2,498 / 2,527 ms | 2 and 3 |

These are medians of small samples. The slowest restore with #73 took
2,519 ms to picture and 2,547 ms to control. A prepared VM took about 2.4 to
2.6 seconds to get ready before the click. H.264 trials hid AV1 support
from Chromium and decoded the real H.264 stream. The private boot mapping
was off. Attempts that found the host busy released the lock before starting
a VM and are not counted.

### Saving and freeing a VM slot

One more GB10 run used the optional private boot mapping on both workers,
720p60 AV1 and a one-VM account limit. The player had **Keep ready**
enabled. Cancelling **Save and release** left the same flight paused.
An injected no-space error at the account server also kept that exact
flight live. The disk error was simulated. Both guests were real.

On retry the service closed in 573 ms from confirmation. Its cgroup
disappeared. Just before saving it was charged 787 MiB, including
318 MiB of anonymous memory and 451 MiB on tmpfs. The only persistent
game record used 112 bytes. **Load saved flight** started a fresh worker
on demand and showed 1 hit through 1 gate at 2,829 ms of race time.
The guest matched every byte, including the private marker and position
(1.2882072925567627, 5, 76.22528076171875). The first saved picture
took 2,072 ms from Load and boost appeared at 2,101 ms. These timings
include the encoder change in #73. Run `vm_save_test --release` to
repeat the cancellation, storage failure, confirmed release and reload.

### Disposable disk check

`vm_disk_test` wrote different random markers to the same path in two
Vector Range VMs and synced both guests. Each VM read back only its own
bytes after pause. A third boot saw neither marker. All three boot IDs
differed and the SHA-256 of the full 4 GiB template stayed unchanged.
Boots took 2.40, 2.39 and 2.26 seconds. Each private volume file was a
512-byte ticket occupying 4 KiB of disk blocks.

The ordinary demo also passed both lifecycle checks. In `vm_idle_test`,
the encoder exited after 60.6 seconds. A new browser recovered the same
Range score and got a guest response. In `vm_switch_test --both`, both
games kept their own progress across fullscreen switches. Moving the
flight released boost, and ending one game left the other resumable.

## Storage and limits

- One exposed slot per build. Each generation uses 112 bytes, comprising
  an 8-byte sequence, 8-byte revision, 64-byte flight and 32-byte checksum
  bound to the owner, title, build and slot. The two files took 8 KiB of
  allocated disk blocks and the directory 4 KiB on the test filesystem.
  The per-player limit is 16 records across builds plus one staging file.
- A stale pause token, stale revision or wrong build fails closed. Short
  writes and injected no-space errors leave the previous flight usable.
  The library keeps the live VM paused on a storage failure. A broken
  newer generation falls back to the previous validated one. If neither
  verifies, the library disables writes and loads until storage is repaired.
- Vector Range, imported games, the owner bookmark and the disposable
  demo retain their normal VM lifetime. The Windows runtime's private
  disk ticket describes the template. Writes go to private mapped pages.
  A guest sync leaves the template unchanged. With the older
  file-copy fallback, the private worker discards the copy at cleanup.
  Vulkan guests have no supported live graphics capture here.
- The optional Slipstream [private boot mapping](VM-GAMES.md) also
  discards guest writes with the VM. Save flight reads the frozen game
  state over a private connection. It works independently of the disk
  layout.

## Reproduce

Follow the [save test steps](ACCOUNTS.md#verify-a-save-and-a-fresh-worker).
Use the same GPU worker, clean-start preparation, account settings,
browser, video mode and coordination lock for both builds. From a
prepared checkout of the older launcher, point `SAVE_TEST` at the new
`tools/launcher/vm_save_test.py` to run the same probe without importing
the new launcher. The baseline deliberately stops only its synthetic
player's disposable service.

```sh
PYTHONPATH="$PWD" .venv/bin/python "$SAVE_TEST" --baseline --lock "$GPU_LOCK"
```

Run `tools.launcher.vm_disk_test`, `tools.launcher.vm_idle_test` and
`tools.launcher.vm_switch_test --both` separately on an idle, prepared
host. On shared hardware hold the operator's exclusive lock from the
idle and load check through each test's cleanup. Release it between tests.

The offline suite simulates storage failures and reopens a fresh store
and a C process using the game's import code for each of 20 round trips.
It also tests a writer killed before rename, cross-owner and cross-build
attempts, damaged generations and concurrent claims. These tests require
no production identities or VM images.
