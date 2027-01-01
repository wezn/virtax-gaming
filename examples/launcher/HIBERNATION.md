# A played Slipstream VM on disk

This is a disposable hardware experiment for the built-in, offline
**Slipstream** game on GB10. To keep a player's progress, use the
[account save](ACCOUNTS.md#save-a-slipstream-flight). The library has
no VM archive upload, download or hibernation control.

## What has to survive

The test starts from the trusted, unplayed VirGL checkpoint. It flies
through a gate, changes direction, freezes the simulation and pauses
the VM. A new worker must recover all of the following from the played
checkpoint.

- The complete game state, byte for byte. This includes the hit mask,
  position, velocity, elapsed time and a private 128-bit marker.
- The exact pre-capture monitor picture, including its frame number.
  A clean opening or a fresh boot fails the check.
- An independent 8 KiB random file written and synced in the private guest
  before play. The restored machine re-reads it with direct I/O, so a
  copy left in the restored page cache cannot hide a missing disk write.
  `direct_disk_match` records that check.
- Working controls. The HUD must first match the saved tick, then report
  a new boost and turn on a frame the monitor actually produced. The
  simulation must advance and keep its original marker.

The test saves a separate 112-byte flight record as a fallback. The
restored guest receives no save record, marker or replay of earlier input.
The comparison data stays in the test process. Reports include scores and
numeric measurements, never the private markers or pictures.

## Handoff

1. Check the trusted game and course, a full private boot disk and the
   renderer's capture support. Keep the source paused. Capture the guest
   RAM, disk, CPU, devices, display and VirGL command journal.
2. Validate the point and export it into a private temporary directory
   on disk. Cap the archive at 2 GiB and reserve 6 GiB of free space.
   Sync the file, rename it and sync the directory.
3. Verify the checksum and import into a second, empty worker on a new
   offline network. Check the screen, game, file and controls while
   the original is still paused. Close this verification worker. Confirm
   the original is still paused and the small fallback is intact.
4. Close the source. Advise Linux to evict only the temporary archive
   from its file cache. Measure the test cgroup with no worker left.
   Verify the archive again and play it in a third, empty worker.
   Each test removes its private files, services and networks on exit.

A failed write or verification must leave the source available. The
fault tests resume it and perform the same input and state checks before
cleaning up. They never fill a shared disk.

## Run one trial

Follow [the VM setup](VM-GAMES.md) and prepare Slipstream. Use a
private checkout on a disk-backed filesystem with the matching worker,
a user systemd manager and cgroup v2. On shared hardware, set
`GPU_LOCK` to the operator's existing coordination file. Run each
command separately while idle. Each invocation acquires exclusive access,
checks host load and existing sessions, and releases access after cleanup.

```sh
.venv/bin/python -m pytest -q tests/test_vm_hibernate.py tests/test_flight_delta.py
.venv/bin/python -m tools.launcher.vm_hibernate_test --lock "$GPU_LOCK"
.venv/bin/python -m tools.launcher.vm_hibernate_test --lock "$GPU_LOCK" --gates 12
.venv/bin/python -m tools.launcher.vm_hibernate_test --lock "$GPU_LOCK" --fault limit
.venv/bin/python -m tools.launcher.vm_hibernate_test --lock "$GPU_LOCK" --fault corrupt
.venv/bin/python -m tools.launcher.vm_hibernate_test --lock "$GPU_LOCK" --fault marker
.venv/bin/python -m tools.launcher.vm_hibernate_test --lock "$GPU_LOCK" --changed-pages
```

`--changed-pages` also accepts `--gates` and `--fault`.

The offline pytest cases simulate the workers. The other commands use
real guests. The limit test sets a 4 KiB export budget. The corruption
test changes one byte of the new private archive after the file sync.
The marker test loads an intact archive into another worker. It changes
one bit of the marker expected by the verifier, keeping the score and
position identical. Only a mismatched guest receipt can pass this test.
A successful fault test reports `source_regained_control` after checking
the original VM against the unchanged proof and sending new input.

`scanout_ms` and `control_ms` run from the start of checksum verification
through the matching worker picture and the first matching frame with
new input. Browser decoding, controller hardware and display latency are
outside this test. See [the browser measurements](RECOVERY.md) for
click-to-picture timings. The cgroup's anonymous and tmpfs charges show
how much VM memory disappeared. Ordinary file cache is reported separately.
Host-wide free memory can change as other applications run.

## Measurements

On 1 January 2027 the first GB10 trial captured a 1-hit race through
1 gate at (1.4433283805847168, 5, 64.06224822998047). The comparison
used all 64 bytes and the complete monitor picture. Capture and durable
write took 1.16 s. The second worker passed the handoff checks in
4.53 s total, including capture and write. Retiring the source took
another 303 ms. Both source and verifier were gone before the final load.

The archive occupied 805.3 MiB. The isolated cgroup peaked at 3.79 GiB
during verification. Its anonymous and tmpfs charge fell by 1,091 MiB
between the paused source and the disk-only measurement. The final
worker showed the same scanout after 3.04 s and responded after 3.08 s.
Reading the archive repopulated about 805 MiB of file cache. Cache
eviction advice applies only to this test's archive and does not
guarantee a cold drive.

Three later trials added the direct disk read and longer flights. Each
restored the complete flight, picture and disk file twice, once beside the
paused source and once from disk alone.

| Flight | Hits | VirGL journal | Archive | Handoff | Anonymous and tmpfs released | Scanout from disk | Control from disk |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 gate, 1.6 s | 1 | 0.56 MB | 844.3 MB | 4.75 s | 1,094 MiB | 3.01 s | 3.06 s |
| 12 gates, 14.2 s | 3 | 4.03 MB | 853.3 MB | 5.46 s | 1,100 MiB | 3.51 s | 3.56 s |
| 22 gates, 25.6 s | 4 | 7.19 MB | 855.9 MB | 5.73 s | 1,103 MiB | 3.94 s | 3.99 s |

There is one trial per row. The journal grew by about 0.3 MB for each
second of flight. Import time stayed near 1.5 s, so the extra restore time
falls between import and the first matching picture, which includes journal
replay. At that rate a flight would meet the 512 MiB budget after roughly
half an hour. That is an extrapolation, not a measurement. The 1-gate run
also held 944 MiB of ordinary file cache before capture. The cause was not
investigated. Its 4.72 GiB peak is not comparable with the 3.83 GiB peak
of the longer runs.

### Storing only changed pages

`--changed-pages` compares each 4 KiB page of the played checkpoint with the
prepared opening. It stores the pages that differ, compressed, and a SHA-256
digest of each complete file. Restore copies the opening into an empty
worker, writes the pages and checks all six digests before the worker
starts. The handoff checks are the same as for a full archive.

| Flight | Full archive | Changed pages | Handoff | Peak memory | Released | Control from disk |
| --- | --- | --- | --- | --- | --- | --- |
| 1 gate | 844.3 MB | 14.0 MB | 5.55 s | 3.01 GiB | 1,094 MiB | 3.13 s |
| 22 gates | 855.9 MB | 15.5 MB | 6.67 s | 3.03 GiB | 1,108 MiB | 4.03 s |

There is one trial per row. The archive was 55 to 60 times smaller and
restore took about as long. Handoff took 0.8 to 0.9 s longer because the
host compares and compresses pages. The write limit, a damaged file and a
wrong marker each left the original playable, with control back within
45 ms of the checks that follow resume.

A page archive is useless without the exact opening it was written
against. The launcher already keeps one opening per checkout, about 847 MB on
disk here, and every archive can share it. The launcher rebuilds that opening after a host reboot, a
driver update or a change to the game or worker. Older page archives are
then refused. A product would have to retain the old opening, or fall back to
the 112-byte saved flight. A full archive does not need the opening, but still
depends on the worker, kernel and driver.

## Limits

This checks a single trusted game and a single host configuration.
The archive depends on the worker, host kernel, VirGL implementation,
GPU and driver. The pinned worker's VirGL journal has a 512 MiB budget.
The renderer can refuse capture when a live context has lost commands
or depends on certain GPU queries. The test checks `checkpointable`
before capture. Replay can also fail even when capture succeeded.
Keep a working copy until a fresh worker has passed the checks.

A full snapshot can contain every byte of a guest, including secrets.
This experiment accepts no input archives, accounts, stores or imported
games. Private mapped disk tickets omit guest writes. Vector Range and
imported Vulkan games have no supported live graphics capture here.
They retain their usual disposable disk and in-memory pause behavior.
