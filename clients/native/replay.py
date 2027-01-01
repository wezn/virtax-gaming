"""Software replay smoke test. Measures CPU work, never physical presentation."""

import argparse
import asyncio
import json
import statistics
import time

from .fixtures import video
from .media import Player
from .protocol import Mode, Stream


async def replay(mode, count):
    packets = await video(mode, count)
    samples = []
    stream = Stream(mode)
    with Player(mode, headless=True) as player:
        for index, packet in enumerate(packets):
            start = time.perf_counter_ns()
            picture = stream.parse(packet, start)
            timing = player.decode(picture)
            player.draw(timing)
            player.present(timing)
            samples.append((time.perf_counter_ns() - start) / 1e6)
            red = player.rgb(mode.width // 3, mode.height * 75 // 1080)[0]
            if not (red > 190 if index % 2 else red < 60):
                raise RuntimeError("Offscreen picture did not match the expected marker")
    return {
        "codec": mode.codec,
        "frames": len(samples),
        "height": mode.height,
        "median_unpaced_cpu_path_ms": round(statistics.median(samples), 3),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frames", type=int, default=24)
    args = parser.parse_args()
    if not 2 <= args.frames <= 600:
        parser.error("Choose 2 to 600 frames")
    for codec in ("av1", "h264"):
        print(json.dumps(asyncio.run(replay(Mode(codec, 720, 60, "balanced"), args.frames))))


if __name__ == "__main__":
    main()
