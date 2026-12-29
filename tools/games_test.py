"""Change trusted games without reconnecting the OBS or waiting-room browsers."""

import argparse
import json
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from serve.game import ROOT
from tools.prove import ensure, save
from tools.walkthrough import action, click, studio


def pixels(page):
    image = page.locator('img[data-frame="0"]').first
    expect(image).to_have_js_property("naturalWidth", 640, timeout=15000)
    return image.evaluate("""async img => {
        await img.decode()
        const canvas = document.createElement('canvas')
        canvas.width = 640
        canvas.height = 360
        const ctx = canvas.getContext('2d')
        ctx.drawImage(img, 0, 0)
        const digest = await crypto.subtle.digest('SHA-256', ctx.getImageData(0,0,640,360).data)
        return Array.from(new Uint8Array(digest), n => n.toString(16).padStart(2, '0')).join('')
    }""")


def run(out, hardware):
    out.mkdir(exist_ok=True, parents=True)
    result = {"timestamp": datetime.now(UTC).isoformat(), "hardware": hardware}
    errors = []
    with (
        tempfile.TemporaryDirectory(dir=out) as local,
        studio(
            out / "studio.log", not hardware, fast=True, options=("--seats", "1"), state_dir=Path(local)
        ) as (cli, _),
        sync_playwright() as pw,
    ):
        browser = pw.chromium.launch()

        def tab(url, width):
            page = browser.new_page(viewport={"width": width, "height": 860})
            page.set_default_timeout(180000)
            page.on("pageerror", lambda error: errors.append(error.name))
            page.goto(url)
            return page

        def still(page, name):
            page.evaluate("document.fonts.ready")
            page.screenshot(path=out / (name + ".png"), full_page=True)

        creator_url = cli("link")
        admin = tab(creator_url, 1280)
        admin.wait_for_selector('[data-do="games"]:enabled')
        wall_url, lobby_url = cli("wall"), cli("lobby")
        wall = tab(wall_url, 1600)
        guest = tab(lobby_url, 390)
        expect(guest.locator(".lobbyWait")).to_be_visible()
        result["opening"] = pixels(admin)
        ensure(result["opening"] == pixels(wall), "OBS did not start on the source")
        choices = json.loads(cli("games"))
        ensure(len(choices["games"]) == 2, "Bundled games unavailable")
        click(admin, "games")
        still(admin, "games")
        admin.set_viewport_size({"width": 390, "height": 850})
        candidate = Path(local) / "new-game"
        shutil.copytree(ROOT / ".build/startrail", candidate)
        manifest = candidate / "moment.json"
        manifest.write_text(manifest.read_text().replace("Startrail", "Startrail Night"))
        staged = cli("stage-game", str(candidate)).split()[-1]
        shutil.rmtree(candidate)
        expect(admin.locator(".gameChoice")).to_have_count(3)
        still(admin, "staged")
        next_game = admin.locator(f'.gameChoice[data-build="{staged}"]')
        expect(next_game).to_contain_text("Startrail Night")
        expect(next_game).to_contain_text("Staged")
        next_game.click()
        still(admin, "confirm")
        action(admin, "game-confirm")
        admin.wait_for_selector('[data-do="move"]:enabled')
        expect(wall).to_have_title("Startrail Night · Play This Moment")
        result["changed"] = pixels(admin)
        ensure(pixels(wall) == result["changed"] != result["opening"], "OBS did not follow the new game")
        ensure(
            cli("wall") == wall_url and cli("lobby") == lobby_url and cli("link") == creator_url,
            "A studio link changed",
        )
        cli("share")
        expect(admin.locator('main [data-do="games"]')).to_have_count(0)
        expect(wall.locator("footer")).to_contain_text("Startrail")
        expect(guest.locator(".lobbyWait")).to_be_visible()
        cli("list-room")
        expect(guest.locator("#enterRound")).to_be_enabled(timeout=12000)
        expect(guest.locator("body")).to_contain_text("Startrail")
        guest.locator("#enterRound").click()
        guest.wait_for_selector('[data-do="move"]:enabled')
        ensure(pixels(guest) == result["changed"], "The viewer started on the wrong game")
        action(guest, "move", key="3")
        ensure(pixels(admin) == result["changed"], "Player modified the source")
        click(admin, "end-confirm")
        action(admin, "end")
        admin.wait_for_selector('main [data-do="games"]:enabled')
        cli("switch-game", choices["selected"][:12])
        admin.wait_for_selector('[data-do="pulse"]:enabled')
        expect(wall).to_have_title("Neon Quay · Play This Moment")
        click(admin, "games")
        expect(admin.locator(".gameChoice")).to_have_count(3)
        cli("unstage-game", staged[:12])
        expect(admin.locator(".gameChoice")).to_have_count(2)
        click(admin, "close")
        result["back"] = pixels(admin)
        ensure(pixels(wall) == result["back"], "OBS did not follow the CLI switch")
        ensure(
            cli("wall") == wall_url and cli("lobby") == lobby_url and cli("link") == creator_url,
            "A studio link changed after the second switch",
        )
        health = json.loads(cli("health"))
        ensure(
            health["guests"] == health["points"] == 1 and not health["cleanup_pending"],
            "A temporary copy or checkpoint is still live",
        )
        ensure(not errors, f"Page exceptions: {errors}")
        browser.close()
        result.update(links_preserved=True, viewer_matched=True, one_guest=True, live_staging=True)
    save(out / "games.json", result)
    print("OBS and lobby links stayed live. The viewer received the selected board. Two switches verified.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hardware", action="store_true")
    parser.add_argument("--out", type=Path, default=ROOT / ".build/games-test")
    args = parser.parse_args()
    run(args.out, args.hardware)
