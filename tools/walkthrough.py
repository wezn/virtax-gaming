"""Drive actual browser sessions over both listeners. Capture no invitation or creator URLs."""

import argparse
import contextlib
import json
import os
import re
import socket
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from serve import cases
from serve.__main__ import keyfile
from serve.game import ROOT
from tools.prove import ensure, save

CLI = ROOT / "ptm"
PROMPT = "I fixed the gate. Can you still dash through it?"


def port_pair():
    with socket.socket() as a, socket.socket() as b:
        for sock in (a, b):
            sock.bind(("127.0.0.1", 0))
        return a.getsockname()[1], b.getsockname()[1]


@contextlib.contextmanager
def studio(
    logfile,
    preview,
    *,
    fast=False,
    game=None,
    play=False,
    review=None,
    viewer_url=None,
    options=(),
    state_dir=None,
    ca_file=None,
    ports=None,
):
    if play and (not preview or game or review):
        raise ValueError("The play command launches the bundled local challenge.")
    port, viewer = ports or port_pair()
    private = keyfile(port)
    env = os.environ.copy()
    if ca_file:
        env["SSL_CERT_FILE"] = str(ca_file)
    if state_dir:
        private = state_dir.resolve() / private.name
        env["PTM_STATE_DIR"] = str(state_dir.resolve())
    if fast and preview:
        env["QUAY_FAST"] = "1"

    def cli(cmd, *arguments):
        return subprocess.check_output(
            [CLI, cmd, *arguments, "--port", str(port)], timeout=240, text=True, env=env
        ).strip()

    with (
        logfile.open("w") as log,
        subprocess.Popen(
            [CLI, "review", review, "--port", str(port)]
            if review
            else [
                CLI,
                "play" if play else "preview" if preview else "run",
                "--port",
                str(port),
                "--viewer-port",
                str(viewer),
                *(["--game", str(game)] if game else []),
                *(["--viewer-url", viewer_url] if viewer_url else []),
                *options,
            ],
            stdout=log,
            stderr=subprocess.STDOUT,
            env=env,
        ) as proc,
    ):
        try:
            deadline = time.monotonic() + 25
            while not private.exists():
                if proc.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError(f"Studio failed to start. See {logfile}")
                time.sleep(0.05)
            yield cli, viewer
        finally:
            if proc.poll() is None:
                try:
                    cli("stop")
                except (subprocess.SubprocessError, OSError):
                    proc.terminate()
            ensure(proc.wait(240) == 0 and not private.exists(), f"Studio teardown failed. See {logfile}")


class Pictures:
    """Capture from the tested browser. Keep game credentials and private UI out of the images."""

    def __init__(self, out):
        self.out = out

    def still(self, page, name):
        page.evaluate("document.fonts.ready")
        expect(page.locator("#dialog[open],#toast:not([hidden])")).to_have_count(0, timeout=10000)
        for image in page.locator("canvas[data-frame]").all():
            expect(image).to_have_attribute("width", "1280")
            expect(image).to_have_attribute("data-painted", re.compile(r"\d+"))
        page.mouse.move(2, 2)
        page.screenshot(path=self.out / f"{name}.png", animations="disabled")

    @contextlib.contextmanager
    def clip(self, page, name):
        yield


def click(page, op):
    page.locator(f'[data-do="{op}"]:visible').first.click()


def action(page, op, *, key=None):
    with page.expect_response(lambda r: r.url.endswith("/api/action")) as response:
        if key:
            page.keyboard.press(key)
        else:
            click(page, op)
    ensure(response.value.ok, f"{op} failed ({response.value.status})")


def check_stream(wall, mode, message, note):
    """The OBS browser must follow the requested view without exposing the operator's UI."""
    expect(wall.locator(".comparison")).to_have_attribute("data-mode", mode)
    expect(wall.locator(".matchResult")).to_contain_text(message)
    expect(wall.locator(".comparison canvas[data-frame]")).to_have_count(2)
    expect(wall.locator("button:visible,textarea:visible,a:visible,input:visible")).to_have_count(0)
    body = wall.locator("body").inner_text()
    ensure(all(v not in body for v in (note, "undefined", "null", "/play#", "/studio#")), "Bad stream text")
    ensure(
        wall.evaluate("""() => [...document.querySelectorAll('.comparison *')].every(n => {
              const b = n.getBoundingClientRect()
              return b.left >= -1 && b.top >= -1 && b.right <= innerWidth + 1 && b.bottom <= innerHeight + 1
        })"""),
        "Broadcast is clipped",
    )


def observe(page):
    # Measure navigation to the first decoded, drawable game frame with active controls.
    return page.evaluate("""async () => {
      const raf = () => new Promise(requestAnimationFrame)
      while(!document.querySelector('#power:enabled') || !document.querySelector('[data-frame="0"][data-painted]')) {
        if(performance.now()>30000) throw Error('No controllable start')
        await raf()
      }
      await raf(); await raf()
      return Math.round(performance.now())
    }""")


def measure_input(page):
    page.evaluate("""() => {
      window.latency = null
      document.addEventListener('click', function sample(event){
        if(!event.target.closest('[data-do="dash"]')) return
        document.removeEventListener('click', sample, true)
        const start = performance.now(), prior = document.querySelector('[data-frame="0"]').dataset.painted
        function poll() {
          const image = document.querySelector('[data-frame="0"]')
          if (image?.dataset.painted && image.dataset.painted !== prior && image.width === 1280) {
            window.latency = Math.round(performance.now()-start)
            document.body.dataset.measured = "yes"
          } else if(performance.now()-start<20000) requestAnimationFrame(poll)
        }
        requestAnimationFrame(poll)
      },true)
    }""")


def run_browser(browser, cli, viewer, pics, report):
    issues = []

    def page(link, width=1280, height=880):
        p = browser.new_page(viewport={"width": width, "height": height})
        p.on("pageerror", lambda e: issues.append(e.name))
        p.on("console", lambda e: issues.append(e.type) if e.type == "error" else None)
        p.set_default_timeout(90000)
        p.goto(link, wait_until="domcontentloaded")
        ensure(not urlsplit(p.url).fragment, "The browser retained a URL credential")
        return p

    def status():
        return json.loads(cli("status"))

    admin = page(cli("link"))
    admin.wait_for_selector("#power:enabled")
    wall = page(cli("wall"), 1440, 810)
    wall.wait_for_selector(".solo canvas[data-painted]")
    pics.still(admin, "studio")
    with pics.clip(admin, "first-try"):
        action(admin, "dash")
        expect(admin.locator(".result")).to_contain_text("Gate held")
    action(admin, "reset")
    admin.wait_for_selector("#power:enabled")
    click(admin, "edit")
    admin.fill("#message", PROMPT)
    click(admin, "save")
    # Four changes produce a non-default release boundary with a known gate bypass.
    with pics.clip(admin, "stir"):
        for count in range(4):
            action(admin, "pulse")
            expect(admin.locator(".dataStrip")).to_contain_text(str(28 + count * 10))
    pics.still(admin, "disturbed")
    before = status()["source"]
    ensure(before["tick"] == 58 and before["wind"] == -3, "Unexpected takeoff state")
    with pics.clip(admin, "share"):
        action(admin, "share", key="s")
        expect(admin.locator("#invite")).to_have_attribute("type", "password")
    invite = admin.locator("#invite").input_value()
    ensure(urlsplit(invite).port == viewer, "Invitation used the private port")
    click(admin, "close")
    data = status()
    room = data["room"]
    ensure(room["prompt"] == PROMPT and len(room["seats"]) == 3, "Incomplete room")
    for seat in room["seats"]:
        for k in ("tick", "field", "sha"):
            ensure(seat["game"][k] == before[k] == room["start"][k], f"Seat mismatch at {k}")
    report.update(
        engine=data["engine"],
        hardware=data["hardware"],
        renderer=before["renderer"],
        start=room["start"],
        prepare_ms=room["warm_ms"],
        restores_ms=[s["ready_ms"] for s in room["seats"]],
    )
    click(admin, "info")
    expect(admin.locator("dialog")).to_contain_text(room["start"]["sha"])
    admin.screenshot(path=pics.out / "details.png")
    click(admin, "close")
    print("Shared a verified tick-58 start. Connecting four isolated browsers.", flush=True)
    players = []
    report["join_ms"] = []
    for n in range(3):
        p = page(invite, 390, 844) if n == 0 else page(invite)
        players.append(p)
        report["join_ms"].append(observe(p))
    first, second, third = players
    standby = page(invite, 390, 844)
    expect(standby.locator(".queue")).to_contain_text("#1")
    pics.still(standby, "queue")
    pics.still(first, "phone")
    pics.still(second, "player")
    pics.still(wall, "starts")
    expect(wall.locator("button:visible")).to_have_count(0)
    ensure(
        not wall.locator("body").inner_text().count("Copy play link"), "Private options visible in stream"
    )
    second.reload()
    observe(second)
    expect(second.locator(".identity")).to_have_text("Pip")
    ensure(status()["room"]["joined"] == 4, "Reload consumed an extra seat")
    first.keyboard.press("ArrowRight")
    expect(first.locator("output")).to_have_text("60%")
    first.keyboard.press("ArrowLeft")
    with pics.clip(second, "power"):
        for _ in range(6):
            second.keyboard.press("ArrowRight")
            second.wait_for_timeout(100)
        expect(second.locator("output")).to_have_text("85%")
    third.locator("#power").fill("95")
    for p in players:
        measure_input(p)
    with pics.clip(wall, "three-dashes"):
        # No call waits for a dash to finish before sending the next.
        for p in players:
            click(p, "dash")
        for p in players:
            p.wait_for_selector("[data-do=retry]:enabled")
            expect(p.locator("body")).to_have_attribute("data-measured", "yes")
        expect(wall.locator(".gold")).to_have_count(1)
    report["click_to_frame_ms"] = [p.evaluate("window.latency") for p in players]
    state = status()
    result = state["room"]["seats"]
    report["results"] = [
        {k: s["game"][k] for k in ("power", "tick", "field", "outcome", "sha")} for s in result
    ]
    ensure(
        [g["outcome"] for g in report["results"]] == ["blocked", "escaped", "blocked"],
        "Unexpected gate behavior",
    )
    ensure(state["source"]["sha"] == before["sha"], "Player steered source")
    ensure(len({g["field"] for g in report["results"]}) == 3, "Identical continuations")
    pics.still(wall, "diverged")
    pics.still(second, "bypass")
    pics.still(first, "blocked")
    print("Verified independent runs. Returning Pip's game to the creator.", flush=True)
    action(first, "retry", key="r")
    first.wait_for_selector("#power:enabled")
    ensure(status()["room"]["seats"][0]["game"]["sha"] == before["sha"], "Retry drifted")
    note = "At 85% I landed on the far side without touching the beam."
    with pics.clip(second, "return"):
        click(second, "report-note")
        second.locator("#message").press_sequentially(note, delay=28)
        action(second, "report")
    submission = time.monotonic()
    expect(second.locator(".submitted")).to_contain_text("Run sent")
    expect(admin.locator(".return")).to_contain_text(note)
    expect(wall.locator("body")).not_to_contain_text(note)
    pics.still(admin, "live")
    standby.wait_for_selector("#power:enabled", timeout=20000)
    report["promotion_after_submission_ms"] = round((time.monotonic() - submission) * 1000)
    expect(second.locator(".submitted")).to_contain_text("Run sent")
    promoted = status()["room"]["seats"][1]
    ensure(
        promoted["name"] == "Sol" and promoted["game"]["sha"] == before["sha"],
        "Stale seat after submission",
    )
    action(admin, "take")
    admin.wait_for_selector("[data-do=jump]:enabled")
    returned = status()
    handoff = returned["room"]["reports"][0]["handoff"]
    ensure(
        handoff["sha"] == returned["inspection"]["sha"] == result[1]["game"]["sha"],
        "Handback pixels changed",
    )
    report["handoff"] = handoff
    report["takeover_ms"] = returned["inspection"]["ready_ms"]
    pics.still(admin, "returned")
    expect(wall.locator(".tiles .tile")).to_have_count(4)
    action(admin, "present")
    check_stream(wall, "run", "original return stays intact", note)
    with pics.clip(admin, "jump"):
        action(admin, "jump")
    continued = status()["inspection"]["tick"]
    ensure(continued > handoff["tick"], "Returned game did not continue")
    expect(wall.locator(".matchCount")).to_have_text([f"Tick {handoff['tick']}", f"Tick {continued}"])
    with pics.clip(admin, "comparison"):
        action(admin, "test")
        admin.wait_for_selector(".verdict.pass")
    pics.still(admin, "patch")
    expect(admin.locator(".testView")).to_contain_text("19 of 19")
    check_stream(wall, "patch", "patch stopped the bypass", note)
    pics.still(wall, "on-stream")
    with pics.clip(admin, "clear"):
        action(admin, "control")
        expect(admin.locator(".verdict")).to_contain_text("changed the outcome")
    pics.still(admin, "tide")
    check_stream(wall, "tide", "Clearing the tide changed the outcome", note)
    report["regression"] = status()["room"]["reports"][0]["results"]
    admin.locator('[data-view="patch"]').click()
    check_stream(wall, "patch", "patch stopped the bypass", note)
    with admin.expect_download() as download:
        click(admin, "export")
    path = pics.out / "download.json"
    download.value.save_as(path)
    case = cases.read(path)
    ensure(case["pixels"] == {"start": before["sha"], "observed": handoff["sha"]}, "Wrong export")
    admin.locator('[data-view="run"]').click()
    admin.wait_for_selector("[data-do=jump]:enabled")
    check_stream(wall, "run", "original return stays intact", note)
    action(admin, "present")
    expect(wall.locator(".tiles .tile")).to_have_count(4)
    action(admin, "present")
    check_stream(wall, "run", "original return stays intact", note)
    action(admin, "back")
    expect(wall.locator(".tiles .tile")).to_have_count(4)
    report["broadcast_verified"] = ["grid", "takeover", "patch", "tide", "back_to_grid"]
    admin.wait_for_selector('[data-do="end-confirm"]:enabled')
    click(third, "leave")
    action(third, "discard-turn")
    standby.wait_for_selector("#power:enabled")
    expect(standby.locator(".identity")).to_have_text("Sol")
    ensure(status()["room"]["seats"][2]["game"]["sha"] == before["sha"], "Queued player inherited progress")
    report["promotion_verified"] = True
    with pics.clip(admin, "source"):
        action(admin, "dash")
        expect(admin.locator(".result")).to_contain_text("Gate held")
    ensure(status()["source"]["sha"] == report["results"][0]["sha"], "Source continuation diverged")
    report["source_independent"] = True
    click(admin, "end-confirm")
    action(admin, "end")
    expect(first.locator(".blank")).to_contain_text("Session closed")
    expect(standby.locator(".blank")).to_contain_text("Session closed")
    wall.wait_for_selector(".solo canvas[data-painted]")
    ensure(status()["room"] is None, "Room retained state")
    ensure(not issues, f"Browser errors: {issues}")
    report["console_errors"] = issues
    print("Queue, handback, continuation, test, download and revocation passed.", flush=True)


def exercise(out, *, preview=False, fast=False, pics_class=Pictures):
    out = out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    report = {"timestamp": datetime.now(UTC).isoformat()}
    with studio(out / "studio.log", preview, fast=fast) as (cli, viewer), sync_playwright() as driver:
        browser = driver.chromium.launch()
        try:
            report["browser"] = browser.version
            run_browser(browser, cli, viewer, pics_class(out), report)
        finally:
            browser.close()
    ensure(report["hardware"] != preview, "Wrong execution backend")
    args = [CLI, "check", out / "download.json"]
    if preview:
        args += ["--preview"]
    check = json.loads(subprocess.check_output(args, timeout=360, text=True))
    ensure(
        check["patched"]["passed"]
        and check["patched"]["blocked"] == 19
        and not check["original"]["passed"],
        "Fixture did not replay",
    )
    ensure(
        check["initial_frame_equal"] and check["original"]["frame_equal"],
        "Native replay was not pixel identical",
    )
    report["cli_replay"] = check
    save(out / "walkthrough.json", report)
    print("Verified downloaded test in a fresh runtime.", out)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / ".build/walkthrough")
    parser.add_argument("--preview", action="store_true")
    args = parser.parse_args()
    exercise(args.out, preview=args.preview)
