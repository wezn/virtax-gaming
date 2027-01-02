# GB10 player capacity results

Tested from 31 December 2026 to 2 January 2027 on one 20-CPU GB10 with the
[fixed workload, pass criteria and safety limits](CAPACITY.md). Each player had
a private disposable VM and a separate authenticated Chromium viewer. The
viewers ran on the same machine, so these counts include their decoding cost.
Serving remote viewers needs its own measurement.

**On the newest build tested, Range at 1080p60 reached four players.** All eight
runs passed, but the worst p95 was 49.6 ms against a limit of 50, and three
earlier builds missed at four. Plan for three if you need a margin. See
[the eight-run series](#range-at-60-hz-eight-runs-at-four-players).

The original baseline, before the sharper picture:

| Workload | Highest repeatable count | Worst input p95 at that count | Lowest distinct fps | Next count |
| --- | ---: | ---: | ---: | --- |
| Range 1080p60 | **3** | 47.6 ms (limit 50) | 59.85 | Four passed once, then missed latency at 50.7 ms. A later build also [missed at four](#range-again-on-a-later-build) |
| Range 1080p120 | **2** | 35.3 ms (limit 40) | 119.95 | Three not measured |
| Slipstream 720p60 | **3** | 33.1 ms (limit 50) | 60.00 | Four not measured |

Each count needs two fresh passes and no completed failure, at that count and
at every smaller one. Slipstream and Range 120 Hz have only lower bounds. Both
of their next trials stopped before any player was scored, one for host memory
pressure and one for CPU pressure at the idle check. Those stops say
nothing about whether the workload would have passed.

The Slipstream rows above and below used its earlier 720p picture. All rows
used 8-bit AV1. The next section repeats some of them with the sharper picture.
## With the sharper picture

Measured on 1 January 2027 with 10-bit AV1 and Slipstream at 1080p. Both
builds of a row ran in the same session, taking turns where two runs are listed.
The limits are unchanged. [What changed in the picture](MEASUREMENTS.md#picture-quality).

| Workload | VMs | Build | Passes / completed | Lowest fps | Worst p95 (ms) | GPU | Encoder |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| Range 60 Hz | 3 | After | 2/2 | 60.00 | 49.4 | 8% | 29% |
| Range 60 Hz | 4 | After | 1/2 | 59.95 | 50.9 | 11% | 39% |
| Range 120 Hz | 2 | Before | 0/2 | 119.80 | 44.7 | 7% | 24% |
| Range 120 Hz | 2 | After | 3/3 | 119.80 | 38.9 | 7% | 37% |
| Slipstream 60 Hz | 2 | Before, 720p | 1/1 | 60.00 | 33.6 | 11% | 9% |
| Slipstream 60 Hz | 2 | After, 1080p | 2/2 | 59.95 | 34.8 | 20% | 19% |
| Slipstream 60 Hz | 3 | After, 1080p | 2/2 | 59.90 | 35.2 | 32% | 30% |
| Slipstream 120 Hz | 2 | Before, 720p | 2/2 | 119.70 | 24.8 | 22% | 18% |
| Slipstream 120 Hz | 1 | After, 1080p | 3/3 | 119.80 | 31.9 | 20% | 18% |
| Slipstream 120 Hz | 2 | After, 1080p | 0/5 | 116.95 | 48.0 | 44% | 37% |

**Range at 60 Hz still fitted three players on this build.** See the
[full comparison](#range-at-60-hz-with-the-sharper-picture). A later build
[passed at four](#range-at-60-hz-eight-runs-at-four-players).

**Two Slipstream players at 120 Hz no longer meet the 40 ms limit here.** They
kept at least 116 distinct fps, and the slower one's p95 was 42 to 48 ms. The
p95 of decoding and drawing in the two local viewers was 17 to 19 ms, against
7 ms at 720p. Remote
viewers decode on their own computers, but that has not been measured. The 60 Hz
setting still fits three players.

Starting to capture the next Slipstream picture during the current encode gave
41.2 and 44.8 ms with two players, against 44.5 and 43.6 ms without. That is
not a gain, so it was left out.

## Original baseline

Gaming `e6cc19dc03` and worker `bda7a6b8a4`, balanced AV1. Range used 18 Mbps
at 60 Hz and 30 Mbps at 120 Hz. Slipstream used 8 Mbps.

| Workload | VMs | Passes / completed | Stopped or interrupted | Lowest fps | Worst p95 (ms) | Spread (ms) | Server cores | Viewer cores | Mean host CPU |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Range 60 Hz | 1 | 2/2 | 3 | 60.00 | 42.2 | 0.0 | 1.00 | 1.57 | 17% |
| Range 60 Hz | 2 | 2/2 | 0 | 60.00 | 44.6 | 5.7 | 2.10 | 2.93 | 29% |
| Range 60 Hz | **3** | 2/2 | 1 | 59.85 | 47.6 | 12.4 | 3.14 | 4.31 | 41% |
| Range 60 Hz | 4 | 1/2 | 2 | 59.90 | 50.7 | 10.8 | 4.52 | 5.94 | 58% |
| Range 120 Hz | 1 | 2/2 | 0 | 119.95 | 33.0 | 0.0 | 2.09 | 2.52 | 27% |
| Range 120 Hz | **2** | 2/2 | 2 | 119.95 | 35.3 | 2.1 | 4.21 | 4.98 | 51% |
| Range 120 Hz | 3 | 0/0 | 1 | | | | | | |
| Slipstream 60 Hz | 1 | 2/2 | 0 | 60.00 | 33.0 | 0.0 | 0.64 | 1.26 | 13% |
| Slipstream 60 Hz | 2 | 2/2 | 2 | 60.00 | 32.6 | 0.3 | 1.32 | 2.14 | 24% |
| Slipstream 60 Hz | **3** | 2/2 | 0 | 60.00 | 33.1 | 2.8 | 2.02 | 3.17 | 37% |
| Slipstream 60 Hz | 4 | 0/0 | 1 | | | | | | |

Spread is the largest p95 difference between players in one run. The lowest
fps and the worst p95 can belong to different players or runs. Server cores
add the VM services and the relay. CPU columns are means over completed runs.
Host CPU also includes unrelated work on a shared machine. Every completed run
answered all 80 inputs per player, with no mode changes or reconnects.

## What limited each workload

**Range at 60 Hz ran out of response time.** In the failed four-player run all
four viewers still decoded 60 distinct fps. The slowest player's p95 was
41.1 ms from input to the responding packet, against 30.6 ms for the fastest
player. Decoding and drawing that packet took 11.0 and 11.3 ms. The difference
arose before the packet reached the viewer. These percentiles describe
different samples and do not add up to the end-to-end p95.

No sampled device was saturated in those runs. Host CPU averaged 58% and
peaked at 73%. The GPU peaked at 14%, the encoder at 40% and GPU
temperature at 43 °C. At least 87 GiB of memory stayed available.

**Local viewers use more CPU than serving.** At every count the
Chromium viewers took more CPU than the VM services and relay together. Three
Range players at 120 Hz project to 74.8% host CPU, just under the 75%
admission limit, and more than half of the trial's share is viewer decoding.
This is a linear projection, not a measurement. It predicts neither fps nor
latency.

Across the 18 completed baseline runs the GPU peaked at 47 °C and the hottest
monitored thermal zone at 64.6 °C.

## Memory for each Slipstream VM

Both changes were tested with one active player, so neither raises the
player count above. The game changed between the two experiments. Compare
only within a row, and do not add the savings.

| Change | Service tmpfs (MiB) | Service charge (MiB) | Service PSS (MiB) | Worst p95 (ms) | Fresh runs per side |
| --- | ---: | ---: | ---: | ---: | ---: |
| Release the staged start after restore | 1855 → 936 | 2501 → 1264 | 639 → 639 | 33.1 → 32.7 | 3 |
| [Map the boot disk privately](VM-GAMES.md) | 935 → 452 | 1264 → 825 | 718 → 749 | 33.6 → 33.2 | 2 |

All ten runs delivered 60 distinct fps. The charge in the first row includes
one run with about 950 MiB of extra file cache, so tmpfs is the steadier
comparison there.

Releasing the staged start makes **resetting a kept game slower**. End to a
new ready VM went from 1.86 to 2.83 s in one comparison. The private
mapping took 2.26 s against 2.87 s for a full copy, also in one comparison.

In the two-guest disk check, each guest wrote a different marker at the same
path and kept it across pause and resume. The read-only source stayed
unchanged and a third guest started clean. Peak memory in that check was
higher with the private mapping, even though tmpfs was lower.

The service charge includes tmpfs. PSS divides shared pages between processes
and already contains the private part. Do not add these columns together.

## Ready, paused and compute-only work

None of these count as players.

| State, one VM | Range charge (MiB) | Slipstream charge (MiB) | Encoder processes |
| --- | ---: | ---: | ---: |
| Ready before Play | 815 | 2152 | 1 |
| Playing | 849 | 2179 | 1 |
| Paused, spare encoder primed | 837 | 2169 | 1 |
| Paused for over a minute | 743 | 2077 | 0 |

These are the original builds. Once the spare encoder expires, each paused VM
gives back about 92 to 94 MiB and one GPU context. The VM itself keeps its
memory and its admission slot.

A CUDA job on its own completed 7,840 kernels at 1,115.5 per second with the
GPU at 88%.

## When another player fails

Two Range players at 1080p60, one fresh pair of VMs per interruption. The
second player had to finish the full workload with its original session, VM
and encoder.

| Interruption to the first player | Second player's fps | Second player's p95 | First player afterwards |
| --- | ---: | ---: | --- |
| Viewer closed | 60.0 | 39.9 ms | Same VM, paused |
| Encoder terminated | 60.0 | 35.7 ms | Playing again |
| VM terminated | 60.0 | 35.6 ms | Off, not offered for resume |

Each shot sent nine audio packets to its own viewer and none to the other.
The VM test overlapped low-priority offline tests. Three other attempts hit a
safety stop and have no result.

With two Slipstream players at 720p60, closing the first viewer left its VM
paused. The second player held 60.0 fps at 33.2 ms, and neither viewer received
audio. Two other attempts were refused or stopped. The encoder and VM
interruptions have not been run on Slipstream.

## Resuming without a spare encoder

[`VIRTAX_GAME_RESUME_LIMIT`](CAPACITY.md#limit-reservations-on-a-shared-account)
can stop paused games from holding a spare encoder. One Slipstream run per
setting at 720p60:

| Spare limit | Click to first picture on resume | Paused service PSS | Resumed play |
| ---: | ---: | ---: | --- |
| 1 | 30 ms | 760 MiB | 60.0 fps, 33.2 ms p95 |
| 0 | 368 ms | 616 MiB | 60.0 fps, 33.2 ms p95 |

## Range again on a later build

Gaming `74d36fe` and worker `14c17a042`, Range at 1080p60 with 8-bit AV1 and the
same pass criteria. The candidate differs only in when the guest samples the newest
Range frame. It is not merged. The builds alternated in order.

| VMs | Current: passes | Current: worst p95 per run (ms) | Candidate: passes | Candidate: worst p95 per run (ms) |
| ---: | ---: | --- | ---: | --- |
| 1 | 2/2 | 42.8, 39.1 | 2/2 | 35.8, 34.5 |
| 2 | 2/2 | 47.2, 41.4 | 2/2 | 35.8, 41.6 |
| 3 | 2/2 | 48.6, 44.6 | 2/2 | 34.7, 40.3 |
| 4 | 3/4 | 48.3, 49.7, **50.2**, 49.4 | 4/4 | 46.6, 40.3, 41.3, 42.9 |

Every player answered all 80 inputs at 59.9 fps or more. The highest repeatable
count is **3** for the current build and **4** for the candidate. The fourth
current run was a comparison after its series had already failed, and cannot
restore the count. Five players were refused before any VM started, because the
projected host CPU of 79 to 80% is above the 75% limit. One candidate attempt at
two players stopped for CPU pressure at the idle check.

**The candidate froze for longer.** At four players, the median of each
player's longest gap between pictures was 42.6 ms, against 28.0 ms. Six of its
16 player runs had a gap over 50 ms, the longest 120.1 ms. None of the 16 current
runs did. No cause has been found. The candidate met a median-gap rule written
before the last runs, but that rule did not consider the longest freezes. It
needs an explanation before it can be a default.

At 120 Hz with one player, both builds passed twice, at 34.0 and 32.7 ms for the
current build and 34.5 and 36.6 ms for the candidate.

### Range at 60 Hz with the sharper picture

Gaming `5785502` and worker `6610f78`, 10-bit AV1, with the same candidate commit
on top. Each build passed twice at one to three players.

| VMs | Current: passes | Current: worst p95 per run (ms) | Candidate: passes | Candidate: worst p95 per run (ms) |
| ---: | ---: | --- | ---: | --- |
| 1 | 2/2 | 42.0, 41.3 | 2/2 | 33.9, 33.8 |
| 2 | 2/2 | 40.6, 39.3 | 2/2 | 36.4, 34.7 |
| 3 | 2/2 | 42.0, 49.4 | 2/2 | 41.5, 34.1 |
| 4 | 1/2 | 49.2, **50.9** | 2/2 | 49.3, 49.3 |

The highest repeatable count is again **3** for the current build and **4** for
the candidate. At four players the candidate's margin was only 0.7 ms. Serving took
4.7 cores and the local viewers 6.8. Host CPU averaged 63%, the encoder peaked
at 44% and the GPU at 15%. One current attempt at four stopped in the GPU
ownership check, which was fixed afterwards.

The long freezes did not return. Each build had one gap just over 50 ms: 50.6 ms
for the candidate at two players and 51.6 ms for the current build at four. A rule
set before this series kept the candidate unmerged if it had more such gaps at
any count, and two players met that. Over both series at four players, 6 of 24
candidate player runs and 1 of 24 current ones had a gap over 50 ms.

### Range at 60 Hz, eight runs at four players

Measured on 2 January 2027 with gaming `6ac25c0` and worker `6610f78`, 10-bit AV1,
and the same candidate commit on top. Each build first passed twice at one to three
players. The number of four-player runs and the rule below were fixed before the
series. Order alternated, and no scored run was stopped or left out.

| Four players, eight runs per build | Current | Candidate |
| --- | ---: | ---: |
| Runs passed | **8/8** | 8/8 |
| Worst p95 in any run | 49.6 ms | 49.0 ms |
| Median of each run's worst p95 | 48.5 ms | 47.2 ms |
| Lowest distinct fps | 59.90 | 59.80 |
| Player runs with a gap over 50 ms | 6 of 32 | 13 of 32 |
| Median of each player's longest gap | 31.4 ms | 37.9 ms |
| Longest gap | 77.4 ms | 93.3 ms |

**Four is repeatable on this build.** The guest's Range code had not changed since
the builds that missed at four, so the better result may be chance. Over the four
series in this page, unmodified builds passed 13 of 16 runs at four players.
Five players have not been run.

**The candidate stays unmerged.** The rule allowed at most two more player runs
with a gap over 50 ms than the current build, and it had seven more. Gaps cluster by
run, so this does not prove that the candidate causes them. The current build now
shows them too, in three of its eight runs. At four players the candidate gained only
1.3 ms in median worst p95, and it no longer raises the count.

## Repeat the tests

Follow [the dry run, hardware procedure and curve command](CAPACITY.md#reproduce).
Use fresh disposable sessions and a new report for every run. Keep the worker,
prepared games, browser, driver, script and video settings fixed within a
comparison. Keep failed and stopped attempts in the record. Hold the shared
hardware window for one trial through cleanup, then release it.
