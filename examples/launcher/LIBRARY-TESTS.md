# Library journeys and recovery checks

These are scripted results from 31 December 2026 on Ubuntu ARM64 with
Chromium 161.0.8219.4. No player feedback was collected. The keyboard,
phone and controller checks use a disposable loopback catalog, a generated
AV1 card and simulated sessions. The separate Slipstream checks below used
real, disposable VMs.

## Finding a game and resuming one

The original main was `7c0bf71`. The integrated build was `fb0db5c`.
The matching worker checkouts were `9e58fa61b` and `bda7a6b8a` respectively.
Other work also landed between revisions, so the results reflect each
complete build.

| From a fresh page | Keys before → after | Player open before → after | First test picture before → after |
| --- | ---: | ---: | ---: |
| Search 500 games for Orbit | 10 → 7 | 174.4 → 67.5 ms | 206.2 → 102.2 ms |
| Resume a paused VM from Home | 9 → 1 | 119.5 → 82.9 ms | 133.7 → 95.7 ms |

- **Search** used `/`, five letters and Enter. Both Orbit and Orbit Rally
  matched. The older build needed two Tabs and another Enter in all nine
  runs. A unique full title now opens on Enter. Duplicate titles still
  require a choice.
- **Resume** used Tab until Resume had focus, then Enter. A paused VM
  now starts with Resume focused. It also resumed with one simulated A
  press. Moving a game from another screen still requires confirmation.
- **Return to library** left focus on the document body in all 18 local
  runs on the original build. Focus stayed on a visible element in all
  18 local and all 18 simulated-link returns on the integrated build.
  The test samples both the transition and the completed reply.

## Startup cost

Times are medians of nine runs per journey and condition after one
warm-up per journey. Each run uses a fresh browser context at 1440 × 900.
The browser clock starts at navigation. Ready means the opening notice
has cleared and a card exists. Player open means the player became visible.
First test picture means the connecting overlay cleared. Timing includes
scripted key dispatch and browser work. It excludes human reaction time,
VM startup and a real stream.

| Browser condition | Journey | Ready before → after | Player open before → after | First test picture before → after |
| --- | --- | ---: | ---: | ---: |
| Loopback | Search | 36.3 → 36.2 ms | 174.4 → 67.5 ms | 206.2 → 102.2 ms |
| Loopback | Resume | 33.8 → 39.3 ms | 119.5 → 82.9 ms | 133.7 → 95.7 ms |
| Keyboard catalog delayed 500 ms | Search | 531.7 → 37.5 ms | 659.5 → 73.9 ms | 686.1 → 562.3 ms |
| Keyboard catalog delayed 500 ms | Resume | 536.6 → 40.8 ms | 620.4 → 82.2 ms | 632.2 → 93.5 ms |
| 80 ms and 10 Mbps, simulated | Search | 678.8 → 494.6 ms | 836.7 → 532.4 ms | 1,082.5 → 797.0 ms |
| 80 ms and 10 Mbps, simulated | Resume | 616.8 → 425.0 ms | 710.3 → 468.0 ms | 724.6 → 502.8 ms |

Local search readiness changed by −0.1 ms. The paused page was ready
5.5 ms later. Both pages opened sooner on the simulated link.

| JavaScript body bytes | Before → after |
| --- | ---: |
| Transferred | 105,975 → 48,084 |
| Decoded | 105,975 → 149,404 |

These counts exclude headers, CSS, fonts and images.
The Library tab initially mounted 48 of 500 game cards, down from 500.
The network limit is Chromium emulation confined to the measured pages.
The 500 ms delay applies only to the keyboard catalog. A host desktop can
still need that layout before the first picture.

## Checks beyond timing

These observations come from the separate scenarios in the local run.
Each case ran once per build. A focus loss means the document body had
focus two animation frames after the action.

| Scenario | Original | Integrated |
| --- | --- | --- |
| Empty library on a phone | No matches | Add your first game |
| Missing host program | One HTTP 404 | Setup instructions, no failed request |
| Unfavorite a game | Focus lost | Focus retained |
| Leave a slow launch in the library | Focus lost | Focus retained |
| Reservation expires before Play | Focus lost | Focus retained |
| Press A on Home with a paused VM | No playback | Same VM resumed |
| Cancel Move here on another screen | Original screen kept playing | Original screen kept playing |

- **First use and discovery.** Empty libraries explain both ways to play.
  The guide copies only static examples. Refresh checks the selected
  launcher configuration. Find games starts a review of approved folders.
  Preview, cancel and import started no game. Hand-edited names and
  favorites survived missing or renamed manifests. In a separate comparison
  with the paginated build `6f18cca`, a new shortcut required ten Show more
  presses to reach by browsing. It now has focus on the first page in all
  four combinations of phone or desktop and manual or reviewed additions.
- **Recovery.** A missing program caused a 404 on the original build.
  The current build explains setup before a start request. Tests also
  cover expired reservations, leaving a slow launch, correcting a bookmark
  and losing a reply after a host action. Timeout tests advance the
  browser clock. They check that writes are never replayed automatically.
- **Two screens.** With the same session open again on another device,
  all four delayed End requests closed the game on `1d1daef`. The
  fix merged in `f4cc398` rejected all four with HTTP 409 and kept the
  session. Cases cover a host desktop and a VM, each still playing or
  paused again. Tests cover canceled transfers and changed viewer identifiers.
- **Preferences.** Existing browser defaults, German keyboard layout,
  touch, statistics and per-game values survived opening and canceling
  settings. A saved override survived reload. Resetting one game removed
  only its own overrides. Blocked or full storage kept changes in the tab.
- **Input and layout.** The suite checks keyboard, synthetic standard
  Gamepad input and emulated touch from the library to playback and back.
  It covers fullscreen return, long titles, focus on later pages, accessible
  names, forced colors, reduced motion, pinch zoom and reflow down to
  320 CSS pixels, plus TV layouts up to 2560 pixels wide. With a solid white
  synthetic cover, conservative title contrast improved from 1.06:1 to
  6.31:1 on desktop and from 1.53:1 to 11.23:1 on the narrow phone layout.
- **Artwork.** Missing, corrupt and stalled covers recovered after a file
  repair and a library refresh. A late response replaced its temporary
  illustration. The test also checks that a valid cover stays cached.

The library suite and all 72 synthetic input replays passed on `fb0db5c`.
After the controls update on `2620024`, the same library journeys and all
76 replays passed. The timings above still refer to `fb0db5c`.

### Keeping focus across two screens

In 15 additional simulated cases on `2620024`, seven updates left focus
on the page and five moved it to the wrong game. For example, canceling
search could focus End on a different VM. The build merged as `235b77f`
had zero of either failure. The cases included returning from settings
and confirmation dialogs, continuing to type in search, and following
the original game when another VM became the most recently paused one.
The controller test also verifies which game actually resumed.

In nine more local runs per journey and build, this follow-up added 554
transferred JavaScript bytes. Median readiness changed from 39.7 to
35.6 ms for 500 games and from 35.9 to 42.9 ms with a paused VM. Both
builds kept the seven-key search, one-key resume and focus on return.

### Reviewing a long list of new games

With 86 synthetic results in **Find games**, we tested widths of 320,
390, 1440 and 1920 CSS pixels. On `235b77f`, **Check again** lost focus
at every width. So did unchecking a game that no longer matched the
filter. On `db3cad3`, all eight cases kept focus inside the review.

Starting at the first checked result, moving through every checkbox
to **Add selected** took 87 Tabs on both builds. On `db3cad3`, one
press of **Right** on the keyboard or D-pad focused **Add selected**
at all four widths. A separate confirmation added the shortcut.
Canceling the review left the library unchanged. Neither action
started a game.

In nine local runs per journey and build, transferred JavaScript grew
from 49,071 to 49,787 bytes and decoded JavaScript from 152,601 to
155,399 bytes. Median readiness for 500 games changed from 33.0 to
36.4 ms and for the paused game from 45.3 to 36.6 ms. These small
differences varied across runs. The offline library suite and all
76 synthetic input replays passed on the merged code.

### Accessibility checks

An automated axe-core 4.10.3 audit found no violations across 19 views
on `fb0db5c`. For checks the tool left incomplete, we verified 128
references to element IDs and sampled 27 text backgrounds. The lowest
sampled contrast was 6.12:1. We also checked the updated **Find games**
dialog at 320 and 1920 pixels. The tool reported no violations. We sampled
the four text backgrounds it flagged for further review. Their lowest
contrast was 8.40:1. Physical phones, controllers, screen reader sessions
and real network field tests remain unverified.

## Separate VM smoke check

One isolated Slipstream run per build used the same `9e58fa61b` worker
and Chromium on the GB10. On `7c0bf71` and `ab17510`, the flight prompt
appeared in 4.36 s on both runs. The player reported 4.19 s and 4.12 s to
the first picture. After scoring, returning to the library and reloading,
Resume took nine keys and one key respectively. The first resumed picture
took 26 ms and 31 ms. Both kept the same session and score of 1, reported
no page errors and released the VM. A single run per build cannot establish
a playback speed improvement. The paused game lives in the running VM.
Ending it or restarting the host can lose that progress.

A follow-up on `fb0db5c` with worker `bda7a6b8a` also resumed on Enter
with the same session and score. It took 4.78 s to the initial picture
and 324 ms to the resumed picture. The VM shut down cleanly. This was
a different worker from the original pair.

To investigate the 324 ms sample, we ran one additional guest on each
of two builds with the same `bda7a6b8a` worker. In each guest we scored
once, returned to the library, reloaded and resumed four times. These
times use the browser clock from Enter until the connecting overlay
cleared. The player starts its own first-frame timer slightly later.

| App | Resume 1 | Resume 2 | Resume 3 | Resume 4 |
| --- | ---: | ---: | ---: | ---: |
| `1d1daef` | 26.6 ms | 29.6 ms | 375.1 ms | 22.7 ms |
| `fb0db5c` | 27.3 ms | 27.5 ms | 26.5 ms | 27.3 ms |

All eight resumes took one Enter and kept the same session and score.
Neither browser reported a page error. Both guests shut down cleanly.
In the slowest attempt, the browser sent the request at 1.9 ms, received
the session reply at 14.8 ms and received the first video message at
367.0 ms. This locates most of that wait after the session reply.
The tests ran on a shared host at different times, with one guest per
build. They cannot establish the cause of a slow frame or a speed trend.

## Repeat the checks

Use a disposable checkout, the project's Python environment with Playwright
Chromium, and FFmpeg with libaom supporting 8-bit and 10-bit AV1. Set
`VIRTAX_SRC` to the matching worker checkout. The library and player
fixtures generate both test pictures before measuring a journey, then
send the one matching the browser's negotiated depth. The library test
also hides 10-bit support in one browser context to exercise 8-bit
playback on systems that normally select 10-bit. Neither test needs
hardware video acceleration.

From the app root, run the following offline checks.

```bash
mkdir -p .build
.venv/bin/python -m tools.launcher.library_test
.venv/bin/python -m tools.launcher.input_trace --out .build/library-input.json
.venv/bin/python -m tools.launcher.library_measure --runs 9 --out .build/library
.venv/bin/python -m tools.launcher.library_measure --runs 9 --simulate-link
.venv/bin/python -m tools.launcher.library_measure --runs 9 --layout-delay-ms 500
```

The first measurement writes synthetic PNGs and `results.json`. Each
measurement prints its per-run JSON. To repeat the original comparison,
create detached worktrees for both revisions. Copy only
`tools/launcher/library_fixture.py` and `tools/launcher/library_measure.py`
from the integrated checkout into the older one. Run the same measurement
commands from each root with the same absolute Python interpreter and
browser, with separate output directories. Keep the same viewport and
change only one simulation option at a time. The older build has no
preview workflow. Its discovery entries in the additions report are null.

To reproduce the two-screen case, start with Vector Range paused. Focus
End, press `/` and type a query. Pause Slipstream in the other browser.
After the status update, press Escape. Focus should be on Resume for
Vector Range in **Also paused**. The offline test exercises these changes
with the same session and status endpoints as the library.

To check a large preview, see `review_games` in
[`library_navigation_test.py`](../../tools/launcher/library_navigation_test.py).
It creates disposable launcher manifests, checks keyboard navigation,
tests the ten-game batch limit and adds a game using a simulated controller.

For a real VM, reserve an idle [prepared host](VM-GAMES.md#verify-on-a-prepared-machine)
exclusively through cleanup. Check host load and call
`tools.launcher.vm_demo.check_idle()` before starting. Skip a busy host. The
existing `.venv/bin/python -m tools.launcher.vm_test --game slipstream --once`
exercises the one-off guest and release path. For the keyboard comparison
use the disposable `vm_test.library(["slipstream"])` fixture, start from
the VM tab, fly until the score is 1, choose Library, wait for Paused and
reload. Count Tab presses until Resume has focus, press Enter and compare
the session identifier and score. End the disposable session and verify
that the VM is off before releasing the reservation.

For the timing follow-up, record the first resume keydown, the first
outgoing JSON request after it, the first text reply, the first Slipstream
video message and the point when the connecting overlay becomes hidden.
Use `performance.now()` for each observation. Record timing and message
type only. Keep link fragments, session IDs and message bodies private.
