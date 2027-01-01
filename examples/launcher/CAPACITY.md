# How many players fit on one GB10?

A player needs a private running VM, a separate authenticated viewer, changing
decoded pictures and responses to that viewer's controls. A **preload** is
ready for Play, with an untouched game and possibly a primed encoder. A
**pause** preserves an existing session without an active viewer. Both can
consume memory and encoder slots. Both count as zero players. The separate
[CUDA contention test](VM-GAMES.md#measure-gpu-contention) measures competition
from compute work, which also counts as zero players.

The [GB10 results](CAPACITY-RESULTS.md) give the measured counts, resource use
and the points that remain unmeasured.

## Fixed local test

Use balanced 10-bit AV1 over loopback with the launcher's normal NVENC presets, the
dedicated Range runtime and a clean Slipstream start. Keep the same game
build, worker, driver, Chromium, script and caches throughout a comparison.

| Profile | Native picture | Target | Configured video | Minimum distinct fps | Maximum p95 input |
| --- | --- | ---: | ---: | ---: | ---: |
| `range60` | 1920 × 1080 | 60 | 18 Mbps | 57 | 50 ms |
| `range120` | 1920 × 1080 | 120 | 30 Mbps | 114 | 40 ms |
| `slipstream60` | 1920 × 1080 | 60 | 18 Mbps | 57 | 50 ms |
| `slipstream120` | 1920 × 1080 | 120 | 30 Mbps | 114 | 40 ms |

For each seat, a fresh Chromium context connects to a disposable loopback
library with its own private worker, offline network, guest disk, RAM, input
and stream. The test presses and releases Space on one screen at a time.
Only that game may respond. It then resets the games and schedules 20 seconds
of simultaneous play. Range gets one aim movement every 20 ms and a shot
every second. Slipstream alternates steering and release every 250 ms.
Each viewer sends 80 Space transitions at staggered, predetermined times.

- Range exposes the test build's eight-bit D3D draw number and Space indicator
  on a small decoded strip. Normal players never see this marker. Wrap counts
  as one new picture. Re-encoding the same game frame adds no credit.
- Slipstream sends the simulation clock, control sequence and boost bit with
  the matching scanout. The probe also checks for changing terrain in decoded
  luma. A repeated picture cannot acknowledge a key.
- Count distinct pictures over the entire shared interval, including any
  freeze at the beginning or end. Measure synthetic key dispatch to canvas
  draw of the changed indicator. Take nearest-rank p95 separately for each
  seat. Physical controls, display scanout and remote network time are extra.
- Require all 80 responses, the scripted movements, native size, codec and
  bitrate settings, zero adjustments and zero reconnects. Actual compressed
  Mbps varies with the scene. Report the minimum fps and highest p95 across
  seats. One failing player fails the whole count.

Start at one. Confirm each passing count in two fresh trials before increasing
the count by one. Stop increasing at the first failure or safety refusal.
Keep failures and interrupted runs in the record. A refused or incomplete
test leaves that point unmeasured. A pass at the harness ceiling gives only
a lower bound. Report each profile separately.

## Limit reservations on a shared account

An operator can set optional environment variables on the **library**
process. Use the same values for every launcher sharing that Linux user
manager. A browser cannot set these limits.

- `VIRTAX_GAME_VM_LIMIT` caps the number of resident VM services (1–64).
  Choose a tested value for the most demanding mix the host will allow.
  The upper end of the configuration range makes no performance claim.
- `VIRTAX_GAME_KEEP_LIMIT` optionally caps **Keep ready** reservations
  (0 through the VM limit). It defaults to the VM limit. A value one below
  the VM limit leaves space for at least one on-demand launch when only
  kept machines are resident.
- `VIRTAX_GAME_RESUME_LIMIT` optionally caps spare encoders for paused
  games (0 through the VM limit). By default each disconnected game can
  prime an encoder for one minute. With a limit, a game that finds no
  free slot skips this step. Its VM and input state stay private and it
  starts the encoder when the viewer returns. This can increase the wait
  for the first picture on resume. It changes neither the initial preload
  nor the settings for active play. Zero disables all pause spares.

For example, if the workload has passed at two players, setting
`VIRTAX_GAME_VM_LIMIT=2` and `VIRTAX_GAME_KEEP_LIMIT=1` allows two one-off
games or one kept and one one-off game. Two speculative preloads cannot
take both places. This example is a policy choice, not a GB10 rating.

A kept machine holds a Keep ready permit and one place in the total
pool. An on-demand machine needs only a place in the total pool. Either
can use any free place, regardless of which player left first.

Every admitted machine keeps its reservations from before boot until the
worker closes, including pauses, disconnections and resets. That protects a
player's ability to resume and avoids promising the same resources twice.
Only the playing phase can count toward throughput. No frame rate,
quality, decoder or encoder setting changes when the pool fills. A new
request gets a refusal. It cannot displace an existing player.

The policy is off by default. Empty lock files in the private runtime
directory coordinate processes. The kernel releases a slot when its
service exits, including after a crash. Leave the files in place. Before
changing the limits or upgrading from a version with a single pool, let
existing services drain. Services started without
limits, other Linux accounts, desktop games and compute jobs are outside
this pool. Keep independent memory, temperature and hardware safeguards.

For [invited players](ACCOUNTS.md), the player server's `max_vms` and
`yield_to_owner` checks still apply first. Use these environment settings on
both the owner and player launchers if they should share a stricter combined
budget. A refusal leaves the requesting player's identity intact and
reveals no other player's name, game or session.

The player server counts the service's systemd runtime directory from
startup through cleanup, including the intervals before and after its
state file exists. An idle check also treats these directories as occupied.
A directory alone never authorizes stopping a VM.

## Reproduce

Run the deterministic CPU simulation first. It uses synthetic counters,
inputs and times. It starts no browser, worker, GPU probe or VM and cannot
establish a hardware capacity.

```bash
.venv/bin/python -m tools.launcher.vm_capacity --profile range60 --players 2
.venv/bin/python -m pytest -q tests/test_capacity_vm.py
```

For hardware, use a [prepared host](VM-GAMES.md#prepare-a-host) and set
`VIRTAX_SRC` to the matching worker. Use a separate checkout and verified
prebuilt caches for both games. Build these once in their own exclusive
window before collecting matched trials. Set `CAPACITY_LOCK` to the existing
file agreed with all users of the host. Run one command at a time, including
during preparation. The runner checks the Range copy-on-write template or
Slipstream checkpoint before starting a worker. The disposable service
also requires a prepared start. A missing template, a failed clone or a
failed mapped boot stops the measurement without building a replacement,
retrying on a different disk path or removing the readiness marker.
Recheck the prepared assets separately before another trial. Ordinary
games retain their usual recovery paths.
For Slipstream, `setup[].private_boot` shows whether each VM used the
[optional private boot mapping](VM-GAMES.md). A staged helper must work
for every participant. The report identifies the helper by digest in
`build.checkpoint_vmm`, or uses `null` for ordinary copies.

```bash
results=$(mktemp -d .build/capacity-XXXXXXXX)
.venv/bin/python -m tools.launcher.vm_capacity --hardware --lock "$CAPACITY_LOCK" \
    --profile range60 --players 1 --out "$results/range60-1-a.json"
```

The lock covers idle checks, startup, measurement and cleanup. A busy lock
returns immediately unless `--wait` gives a queue timeout in seconds (at most
900). Each run creates a new report. Exit codes are 0 for pass, 1 for failed
quality or responsiveness, and 2 for a stopped trial or invalid invocation.
Do not reuse a report path or send private worker logs.

To inspect the same one-player session after the spare encoder's timeout,
add `--pause-expiry`. This extends only the paused observation. The trial
keeps the lock and safety checks active until cleanup. Look for a paused
VM and zero `encoder_processes` in `paused_late`.

To check a requested reconnect, use `--resume-check` on a single hardware
player. After the normal workload and pause observation, a fresh viewer
must resume the same session and VMM, pass the input challenge and finish
the identical 20-second test again. A new encoder on the requested
connection is allowed. These reports contribute no capacity credit.

```bash
VIRTAX_GAME_VM_LIMIT=1 VIRTAX_GAME_RESUME_LIMIT=0 \
    .venv/bin/python -m tools.launcher.vm_capacity --hardware --lock "$CAPACITY_LOCK" \
    --profile range60 --resume-check --out "$results/resume-no-spare.json"
```

Compare with a separate trial using a limit of 1. Check
`paused.seats[0].encoder_processes`, the two `setup` entries in play and
resume order, and each player's input delay and distinct fps. The
`click_to_draw_ms` field measures the click event through the first
decoded canvas draw, excluding page navigation. The runner refuses a
paused sample above the spare limit and records the policy in
`build.admission` when enabled. Use the same limits throughout a curve.

### Check peer isolation

After two players pass, exercise one interruption per fresh two-VM trial.
Use the same disposable library, profile, lock and safety limits. For example,

```bash
.venv/bin/python -m tools.launcher.vm_capacity --hardware --lock "$CAPACITY_LOCK" \
    --profile range60 --players 2 --fault viewer --out "$results/viewer-loss.json"
```

Use separate output files for `--fault encoder` and `--fault guest`. The
viewer test closes the first page without sending End. The other two send
SIGTERM through a process descriptor after verifying the exact FFmpeg or
VMM process twice in the first disposable service. No PID, unit name or
existing player can be supplied on the command line.

On Range the first player shoots the center target before timing starts.
Only the first viewer may receive audio. The second player's first timed
shot must then send packets only to the second viewer. The test saves
packet counts without recording sound. Each row of `audio_packets` is one
shooter's interval. The two columns show the packets received on each
viewer. Both diagonal counts must be positive and both others zero.
Slipstream has no audio stream. Its one row must show zero packets on
both connections before the interruption. The surviving viewer must
also stay silent throughout its measured workload.

The second player runs the full 20-second workload across the interruption.
It needs the same session, VMM and encoder, all responses and, for Range,
audio packets. The report lists the first game's phases and whether the
interruption was confirmed. Viewer loss must leave the same VM paused.
A one-off guest that exited must no longer appear playable or resumable.
An encoder interruption requires the original encoder to exit. These
isolation trials earn no capacity credit.

### Check compute alone

For a separate compute-only sample, build the existing bounded CUDA load
for this GB10. Run it on its own during an idle hardware window.

```bash
mkdir -p .build/measurements
nvcc -O3 -arch=sm_121 tools/windows/gpu_load.cu -o .build/measurements/gpu_load
.venv/bin/python -m tools.launcher.vm_capacity --hardware --lock "$CAPACITY_LOCK" \
    --compute-only --out "$results/compute.json"
```

The compute diagnostic runs batches of four kernels with 2,500 iterations
for six seconds. It uses no VM, encoder or viewer. The report shows
completed kernels and device load, with zero players and no capacity
estimate. The curve reader rejects it. Use the separate CUDA contention
test for a simultaneous game and compute job.

### Inspect resource use

On workers where a different group owns the VMM, ordinary access to
`smaps_rollup` or `io` can fail. With existing noninteractive sudo access
you may add `--worker-pss` to read just those two numeric files with
`sudo -n cat` for members of the disposable VM services. The harness
and guests still run as the ordinary account. This option is off by default.

Keep each build's reports together. To summarize a single matched series,
pass its files to the reader. It rejects simulated results, different
profiles, duplicate trial IDs and mismatches in the launcher fingerprint,
worker pin, validated cache record, worker helper, Chromium or driver.
The harness checks the cache record and helper again after teardown. The
fingerprint records a digest and excludes file contents and local paths.
Check separately staged binaries and the worker checkout as well.
The reader reports the highest contiguous count
with at least two passes and no completed failures. A safety stop remains
visible and contributes no passing evidence.

```bash
.venv/bin/python -m tools.launcher.vm_capacity --profile range60 --curve "$results"/range60-*.json
```

The reader rechecks each saved pass against frame counts, input responses,
motion, button events, mode changes and one measured encoder per service.
It retains completed failures. Each row's `cost` summarizes all completed
trials at that count. `max_fps_spread` and `max_p95_spread_ms` show
the largest gap between players **in the same trial**. Server and viewer
CPU are separate averages of per-trial totals. GPU and video engine peaks
are whole-device samples. Unknown counters stay `null`, including service
PSS if any process was unreadable. No cost is inferred for a stopped run.

Each row's `phases` separates `preloaded`, `playing`, `paused` and any
`paused_late` samples. `observations` counts completed trials that measured
that phase. Only playing contributes to the player score. Within a phase,
`services` gives mean totals across the VMs in each trial. `viewer` and
`relay` show the local browser tree and launcher separately. Add relay and
service cores for host-side serving cost. VMM and encoder cores are already
included in services. Each uses its own sampling interval. Memory numbers
are end-of-interval snapshots. Read `private_mib` and `shared_pss_mib` as a
breakdown of `pss_mib`. The cgroup charge overlaps those mappings.

Peak device values and the largest individual service stalls or memory
peak are maxima across the observations. They need not occur together.
The memory peak is cumulative since that service started, so a paused
sample can still show a high startup peak. A missing counter makes its
summary `null`. Earlier snapshot-only reports can contribute memory
without a CPU or I/O rate. A stopped point alone has no phase measurements.

Use each row's `player_evidence` to distinguish a low frame rate from a
late input. It includes every player tied for lowest fps or highest p95,
plus anyone who failed a check. The two extremes can belong to different
VMs. `trial` counts completed runs at that size in input order, starting
at one. `seat` starts at zero. The response times, queue depths and
service stalls in one entry all refer to that seat. If any player's p95
is missing the row cannot name a highest p95. Missing counters stay
`null`. A failed check identifies the first missed target on the ladder.
Identifying its cause requires the accompanying resource samples.

## Screen the next trial

The original manual ladder ends at four. For a trial at five through
eight players, pass all preceding reports from the same series to
`--previous`. The same check is optional at two through four. The
measurement must include the CPU count recorded by this version. For
example, after two successful fresh trials at each count through four,
preview one additional player without taking the lock or starting a VM.

```bash
.venv/bin/python -m tools.launcher.vm_capacity --profile range60 --players 5 \
    --previous "$results"/range60-*.json
```

A projection has no player credit. Read `blocked` before proceeding. A
missing repeat, completed failure, mixed builds or missing costs prevent
advancement. The check takes the largest estimate across completed trials
at the preceding count. It adds one average share of scope and service CPU
to host utilization. It scales scope CPU and whole-device GPU, encode and
decode utilization by the ratio of player counts. It also includes actual
costs of any completed trial at the requested count without scaling them.

A projection blocks at 75% host CPU, nine of the ten scope cores, 5 GiB
peak scope memory or 80% on any GPU or video engine. The largest recorded
peak of any one VM service (`prior_service_peak_mib`) must also be below
5 GiB. Include every recorded phase, even a late pause. Individual
services can peak at different times, so the check uses the largest
peak without summing or scaling them. Prior samples must also have left the full
admission reserves in available memory and shared memory. Low estimates
cannot guarantee good frame times or safe operation.

For a single guarded hardware attempt add `--hardware --lock "$CAPACITY_LOCK"`
and `--out` with a new filename. The estimate runs before queuing. The
runner verifies the launcher, worker pin, prepared assets, CPU count and
driver before starting any VM. It also checks that projected workload
CPU plus current idle utilization still fit under the 75% threshold. The full comparison, including the actual
browser version, must match after cleanup. Never omit a completed failure
to proceed. Each repeat still needs its own exclusive window.

## Live limits

The harness starts one VM at a time. It keeps at least 32 GiB
available on the host and 12 GiB free in shared memory, plus another 8 GiB
before admission. It checks pressure and temperature, refuses a busy host,
watches for another game or new foreign GPU context and aborts at 75 °C GPU
or 85 °C on any monitored thermal zone. Each test service has a 6 GiB
memory high limit, an 8 GiB maximum, six cores of CPU quota and a 180 s
lifetime. The guard stops above 5 GiB charged or on a pressure event. It checks
both current usage and the kernel's peak for each new cgroup, so a
temporary allocation between samples can also stop the trial. The
trial timeout is 140 s plus cleanup. Keep the normal driver limits in place.

A monitored task can exit between the driver's context list and the service
process list. The guard pins previously seen test processes with Linux
process descriptors and checks their service membership before sampling.
An exited task awaiting collection can already be absent from
`cgroup.procs`. In this case the kernel must still report its exact
trial cgroup and the same task number on the open process descriptor.
A task can also leave `cgroup.procs` while its last threads still close
the GPU. If it was pinned before the reading and still names its exact trial
cgroup, the guard waits up to half a second for its descriptor to report
the exit. All paths require a descriptor-confirmed exit and a second safe GPU
reading with no unexplained contexts. The interval's
`verified_exits` records these events. Unknown or live external tasks
still stop the trial.

## Read the report

`setup` reports the service's preparation time and the time from opening
a new browser page through the first verified draw. The latter includes
navigation and connection setup. A stopped report can contain the last
aggregate safety sample in `guard`.
`players` gives per-screen evidence, including input backlog, decoder queue,
packet-to-draw time and the largest gap. For the response frames,
`input_to_packet_p95_ms` includes input forwarding, guest work, encoding
and delivery over loopback. `response_decode_draw_p95_ms` covers that
packet's arrival in the browser through drawing the decoded picture.
These percentiles describe different parts of the path. Their sum is
not the p95 of end-to-end delay.

`cost` gives resource samples during
play, including CPU seconds and core equivalents for each service, the
launcher relay and the local viewer tree. The resource interval includes the
1.5 s synchronized lead-in and a brief drain. The scoring window stays at
20 s. The relay includes the test runner. Encoder and VMM CPU are already
part of the service total. The kernel includes guest time in VMM CPU.
Each group's `seconds` gives its own sampling interval. When available,
`cpu_stall_pct` and `io_stall_pct` use changes in the cgroup's pressure
counters. They measure the fraction of time with at least one task waiting
for the CPU or I/O. They can overlap. Read them alongside CPU throttling,
viewer decode queues and input backlog. Keep the groups separate.
The viewer includes Playwright and Chromium. The scope includes
both the relay and viewer, plus sampling helpers. Local decoding competes
with the server on this machine. Subtracting its CPU time does not measure
remote-viewer capacity.

The point-in-time sections `preloaded`, `playing` and `paused` show memory and
encoder processes. Preloaded and paused snapshots include short, two-second
samples of resource use. A negative process counter difference, possible
when a process exits, appears as `null`. Immediately after viewer loss the
launcher can prime a spare encoder for a minute. Cgroup charges include kernel and temporary file
memory. `tmpfs_mib` is the shared memory charge. `other_file_mib` excludes
that charge. `anon_mib` includes private dirty pages of copy-on-write
mappings. File pages can be charged to the cgroup that first loaded them.
PSS divides shared mappings among processes. Private memory and
the proportional share of shared pages are components of PSS. Never add
these to PSS, add PSS to the cgroup charge, or sum RSS across VMs.
`unreadable` counts processes missing from process-level measurements.
Process I/O differences describe storage bytes from the sampled processes,
in MiB per interval. They exclude traffic served entirely by the page cache.
If either endpoint missed a process, current harness reports mark its
group's interval I/O unknown. A task that exits between samples can also
leave an incomplete process total.
GPU and video engine counters cover the whole device. The driver's
`sessions` counter can read zero with NVENC in use. Check each service's
`encoder_processes` and engine load as well. The GB10 reports no
separate framebuffer usage here. Track available unified memory alongside
the cgroup and mapping figures. An idle context alone says little about GPU
load.
