"""Record the two hardware acceptance tests. Temporary captures remain under .build."""

import argparse
import base64
import json
import time
from contextlib import contextmanager
from pathlib import Path

from serve.game import ROOT
from tools import kit_walkthrough, walkthrough
from tools.prove import ensure


class Recording(walkthrough.Pictures):
    @contextmanager
    def clip(self, page, name):
        target = self.out / "clips" / name
        target.mkdir(parents=True, exist_ok=True)
        frames = []
        page.bring_to_front()
        session = page.context.new_cdp_session(page)
        start = time.perf_counter()

        def save(raw):
            t = time.perf_counter() - start
            file = f"{len(frames):04}.jpg"
            (target / file).write_bytes(raw)
            frames.append([round(t, 4), file])

        def event(data):
            save(base64.b64decode(data["data"]))
            session.send("Page.screencastFrameAck", {"sessionId": data["sessionId"]})

        save(page.screenshot(type="jpeg", quality=96))
        session.on("Page.screencastFrame", event)
        try:
            session.send("Page.startScreencast", {"format": "jpeg", "quality": 96, "everyNthFrame": 1})
            page.wait_for_timeout(120)
            yield
            page.wait_for_timeout(400)
        finally:
            session.send("Page.stopScreencast")
            session.detach()
        save(page.screenshot(type="jpeg", quality=96))
        (target / "frames.json").write_text(json.dumps(frames))
        ensure(len(frames) > 2, f"No frames recorded for {name}")
        print(f"{name}  {len(frames)} frames in {frames[-1][0]:.2f} s", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / ".build/recording")
    parser.add_argument("--only", choices=["neon", "kit"])
    args = parser.parse_args()
    if args.only != "kit":
        walkthrough.exercise(args.out / "neon", pics_class=Recording)
    if args.only != "neon":
        kit_walkthrough.exercise(args.out / "kit", pics_class=Recording, archive=True)
