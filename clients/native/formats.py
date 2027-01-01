"""Find which video formats this computer really decodes, before asking for one.

Each check decodes a full-size still picture with one decoder and reads a pixel
back. A driver that opens but cannot decode a format therefore never wins.
"""

from dataclasses import dataclass, field
from pathlib import Path

from .media import BACKENDS, MediaError, Player
from .protocol import Mode, Picture

CLIPS = Path(__file__).parent / "probes"
NAMES = {
    "av1-10": "AV1 10-bit",
    "av1": "AV1",
    "h264-52": "H.264",
    "h264": "H.264",
}


def works(codec, backend):
    data = (CLIPS / f"{codec}.bin").read_bytes()
    mode = Mode(codec, 1080, 60, "balanced")
    try:
        with Player(mode, headless=True, decoder=backend) as player:
            player.draw(player.decode(Picture(data, 0, 1, None, None)))
            return min(player.rgb(960, 540)) > 250 and max(player.rgb(200, 540)) < 5
    except (MediaError, OSError):
        return False


@dataclass
class Formats:
    """Working decoders by format, best first."""

    found: dict = field(default_factory=dict)

    @classmethod
    def probe(cls, backends=BACKENDS):
        found = {}
        for codec in ("av1-10", "av1", "h264-52"):
            if working := [b for b in backends if works(codec, b)]:
                found[codec] = working
        return cls(found)

    def hardware(self, codec):
        return any(b != "cpu" for b in self.found.get(codec, ()))

    def order(self, fps, chosen="auto"):
        """Formats to request in turn. Each later one is a fallback."""
        ranked = [c for c in ("av1-10", "av1", "h264-52") if c in self.found]

        def cost(codec):
            # Prefer the GPU, then better pictures. On the CPU alone, 10-bit
            # takes about half as long again, too much above 60 fps.
            return not self.hardware(codec), codec == "av1-10" and fps > 60 and not self.hardware(codec)

        ranked.sort(key=cost)
        if chosen == "h264":
            chosen = "h264-52"
        if chosen in ranked:
            ranked.remove(chosen)
            ranked.insert(0, chosen)
        # The server allows level 5.2 above 60 fps only. Older H.264 stays at 60.
        return ["h264" if c == "h264-52" and fps <= 60 else c for c in ranked]
