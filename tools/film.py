"""Edit the browser recordings into a silent, captioned walkthrough. No synthetic game frames."""

import argparse
import bisect
import json
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from serve.game import ROOT

WIDTH, HEIGHT, FPS = 1920, 1080, 24
GREEN = "#83f5cd"
LILAC = "#bdb6ff"
PEACH = "#ffba92"
WHITE = "#f4f4fb"
GRAY = "#c3c6d6"
MONO = "#9296ae"
MARGIN = 63


def read(file):
    return json.loads(file.read_text())


@lru_cache(maxsize=24)
def font(size, face="space-grotesk", weight=600):
    f = ImageFont.truetype(next((ROOT / "web/fonts").glob(face + "*.woff2")), size)
    if face != "ibm-plex-mono":
        f.set_variation_by_axes([weight])
    return f


def mono(size):
    return font(size, "ibm-plex-mono", 500)


def wrap(text, typeface, width):
    lines = []
    for line in text.split("\n"):
        current = ""
        for word in line.split():
            new = (current + " " + word).strip()
            if current and typeface.getlength(new) > width:
                lines.append(current)
                current = word
            else:
                current = new
        lines.append(current)
    return lines


def words(draw, origin, text, face, color, leading, width):
    x, y = origin
    for line in wrap(text, face, width):
        if face.getlength(line) > width:
            raise ValueError(f"Caption overflow {line}")
        draw.text((x, y), line, font=face, fill=color, anchor="ls")
        y += leading
    return y


@dataclass
class Shot:
    folder: str
    name: str
    seconds: float
    title: str
    description: str
    label: str
    color: str = GREEN
    full: bool = False


def storyboard(neon, kit):
    s = neon["start"]
    wait = neon["prepare_ms"] / 1000
    gpu = s["gpu_bytes"] / 2**20
    joins = neon["join_ms"]
    a = neon["regression"]["original"]
    c = neon["regression"]["cleared"]
    if not (
        neon["hardware"] and kit["verified_after_restart"] and neon["cli_replay"]["original"]["frame_equal"]
    ):
        raise ValueError("Run both hardware workflows first")
    return [
        Shot(
            "neon",
            "studio",
            5.0,
            "Can chat break this gate?",
            "A developer is testing a dash on stream. Can viewers try the same moment without downloading a build?",
            "01   THE STUDIO",
        ),
        Shot(
            "neon",
            "first-try",
            4.4,
            "My dash stops short.",
            "Neon Quay runs inside an ARM64 Virtax VM. The browser shows its actual virtual monitor.",
            "01   THE STUDIO",
        ),
        Shot(
            "neon",
            "stir",
            5.0,
            "Change the tide.",
            "Four pulses change the water texture on the GPU. The robot samples it to calculate each dash speed.",
            "01   THE STUDIO",
        ),
        Shot(
            "neon",
            "share",
            6.5,
            "Press S to share.",
            "Virtax captures the running machine at tick 58, resumes the source and creates three private copies.",
            "02   THE FORK",
        ),
        Shot(
            "neon",
            "details",
            6.0,
            f"{s['capture_ms']} ms to capture.",
            f"The graphics journal alone is {gpu:.1f} MiB. Preparing and checking all three seats takes another {wait:.2f} seconds.",
            "02   THE FORK",
        ),
        Shot(
            "neon",
            "restore-map",
            7.1,
            "Restore the GPU too.",
            "Each VM boots from the same capture. The renderer replays its VirGL command journal to rebuild the live textures.",
            "02   THE FORK",
        ),
        Shot(
            "neon",
            "starts",
            5.0,
            "Four matching screens.",
            "Each copy must match the saved process, game tick, water checksum and every monitor pixel before it opens.",
            "02   THE FORK",
        ),
        Shot(
            "neon",
            "phones",
            5.6,
            "One link for chat.",
            f"Prewarmed seats were playable in {min(joins)} to {max(joins)} ms on loopback. The fourth viewer waits for a clean copy.",
            "03   PLAYERS",
            PEACH,
        ),
        Shot(
            "neon",
            "power",
            4.4,
            "Pip tries 85%.",
            "Each ticket controls one copy. Nova picks 55% power and Echo goes for 95%.",
            "03   PLAYERS",
            PEACH,
        ),
        Shot("neon", "three-dashes", 5.0, "", "", "", full=True),
        Shot(
            "neon",
            "diverged",
            4.7,
            "Pip got through.",
            "Two runs stopped at the gate. The creator's copy is still waiting. This read-only view fits a single OBS source.",
            "03   PLAYERS",
            PEACH,
        ),
        Shot(
            "neon",
            "return",
            5.5,
            "Send the run back.",
            "Pip adds a note. Virtax takes a second snapshot, this time of the player's running VM.",
            "04   THE HANDBACK",
            LILAC,
        ),
        Shot(
            "neon",
            "live",
            4.2,
            "A playable report.",
            "The creator can open the returned machine even after the player leaves.",
            "04   THE HANDBACK",
            LILAC,
        ),
        Shot(
            "neon",
            "jump",
            5.1,
            "Take control.",
            f"The return opened in {neon['takeover_ms'] / 1000:.2f} seconds. I can jump from the far side while the saved copy stays intact.",
            "04   THE HANDBACK",
            LILAC,
        ),
        Shot(
            "neon",
            "comparison",
            6.7,
            "Replay the exact input.",
            "Restore tick 58 twice. Check the original run against Pip's frame, then load a replacement collision rule in the other VM.",
            "05   THE FIX",
        ),
        Shot(
            "neon",
            "patch",
            5.9,
            "19 of 19 blocked.",
            f"The old rule missed {a['tested'] - a['blocked']} power settings. The new rule checks the entire path between ticks.",
            "05   THE FIX",
        ),
        Shot(
            "neon",
            "clear",
            4.8,
            "Does the GPU state matter?",
            "Restore the same start again. Keep the old code and 85% power. Clear just the water textures.",
            "05   THE CONTROL",
        ),
        Shot(
            "neon",
            "tide",
            5.3,
            "Now Pip is blocked.",
            f"The wind changed from {a['wind']} to {c['wind']}. Recreating only the robot's position would have missed this bug.",
            "05   THE CONTROL",
        ),
        Shot(
            "neon",
            "case",
            6.0,
            "Keep it as a test.",
            "The downloaded file reproduces this deterministic game in a new VM, after the room closes.",
            "05   COMMAND LINE",
        ),
        Shot(
            "kit",
            "studio",
            5.7,
            "Another game. Same studio.",
            "Startrail uses four small C hooks. Its board is generated at boot and lives in a GPU texture.",
            "06   GAME KIT",
            PEACH,
        ),
        Shot(
            "kit",
            "moves",
            5.3,
            "Each step burns a tile.",
            "Nova plays four moves. A brand new game could have a different board, even with the same inputs.",
            "06   GAME KIT",
            PEACH,
        ),
        Shot(
            "kit",
            "takeover",
            4.6,
            "Continue Nova's route.",
            "The creator gets the actual board at move five and can play the next turn.",
            "06   GAME KIT",
            PEACH,
        ),
        Shot(
            "kit",
            "follow",
            5.5,
            "Verify the route.",
            "Replay the buttons from the shared VM. Compare the score, game fingerprint and final pixels.",
            "06   GAME KIT",
            PEACH,
        ),
        Shot(
            "kit",
            "reopened",
            6.4,
            "After the stream.",
            f"Both snapshots were kept privately ({kit['archive_bytes'] / 2**30:.2f} GiB). A new studio restored them and verified the same route.",
            "07   SAVED REVIEW",
            LILAC,
        ),
        Shot(
            "neon",
            "source",
            5.0,
            "The source is yours.",
            "Back in Neon Quay, the creator can still play independently. End the room to revoke its link and discard unsaved copies.",
            "07   THE SOURCE",
            LILAC,
        ),
        Shot(
            "neon",
            "end",
            6.0,
            "Play This Moment",
            "Give chat a playable moment. Get back a bug report you can keep playing.",
            "VIRTAX   /   ARM64 + GPU",
        ),
    ]


def brand(draw, x, y):
    draw.rounded_rectangle((x, y, x + 52, y + 52), radius=14, fill=GREEN)
    draw.polygon([(x + 12, y + 12), (x + 35, y + 26), (x + 12, y + 40)], fill="#11231f")
    draw.polygon(
        [
            (x + 27, y + 13),
            (x + 42, y + 22),
            (x + 42, y + 30),
            (x + 27, y + 39),
            (x + 27, y + 33),
            (x + 36, y + 26),
            (x + 27, y + 19),
        ],
        fill="#11231f",
    )
    draw.text((x + 68, y + 27), "Play This Moment", font=font(34, weight=650), fill=WHITE, anchor="lm")


def framing(shot, index, total):
    image = Image.new("RGB", (WIDTH, HEIGHT), "#0c0d13")
    d = ImageDraw.Draw(image)
    brand(d, MARGIN, 82)
    d.text((MARGIN, 272), shot.label, font=mono(21), fill=shot.color, anchor="ls")
    face = font(64, weight=650)
    pos = words(d, (MARGIN - 2, 363), shot.title, face, WHITE, 71, 463)
    pos = words(d, (MARGIN, pos + 6), shot.description, font(31, "manrope", 540), GRAY, 45, 458)
    if pos > 940:
        raise ValueError(f"Text too long: {shot.name} ({pos})")
    d.text((MARGIN, 953), "VIRTAX  /  NVIDIA GB10", font=mono(19), fill=MONO, anchor="ls")
    d.text((MARGIN, 992), f"{index + 1:02d}   /   {total:02d}", font=mono(19), fill=shot.color, anchor="ls")
    for j in range(total):
        left = MARGIN + 154 + 12 * j
        d.rounded_rectangle((left, 982, left + 7, 990), 2, fill=shot.color if j <= index else "#30313b")
    return image


def fit(image, max_width, max_height):
    w, h = image.size
    ratio = min(max_width / w, max_height / h)
    if ratio == 1:
        return image.convert("RGB")
    return image.convert("RGB").resize((round(w * ratio), round(h * ratio)), Image.Resampling.LANCZOS)


def proof_frame(data, ending):
    im = Image.new("RGB", (1280, 816), "#15171f")
    d = ImageDraw.Draw(im)
    d.text(
        (68, 80),
        "PLAY THIS MOMENT   /   " + "LOCAL RUN" if ending else "NEON QUAY   /   EXPORTED CASE",
        font=mono(27),
        fill=GREEN,
    )
    d.line([(68, 153), (1212, 153)], fill="#373847", width=2)
    if ending:
        lines = [
            ("$ ./ptm run", WHITE),
            ("$ ./ptm link", WHITE),
            ("$ ./ptm share", WHITE),
            ("", WHITE),
            ("Studio   ·   Private control", GRAY),
            ("OBS      ·   Read-only stream", GRAY),
            ("Viewer   ·   One private copy per seat", GRAY),
        ]
    else:
        result = data["cli_replay"]
        lines = [
            ("$ ./ptm check docs/evidence/neon/download.json", WHITE),
            ("", WHITE),
            (f"Start pixels match           {str(result['initial_frame_equal']).lower()}", GREEN),
            (f"Returned pixels match        {str(result['original']['frame_equal']).lower()}", GREEN),
            ("", WHITE),
            (f"Original gate                {result['original']['outcome']}", PEACH),
            (f"Patched gate                 {result['patched']['outcome']}", GREEN),
            (f"Power settings blocked       {result['patched']['blocked']} / 19", GREEN),
        ]
    for row, (line, color) in enumerate(lines):
        d.text((68, 204 + 66 * row), line, fill=color, font=mono(36))
    return im


def restore_map(data):
    im = Image.new("RGB", (1280, 816), "#15171f")
    d = ImageDraw.Draw(im)
    d.text((66, 68), "ONE CAPTURE   /   THREE INDEPENDENT MACHINES", font=mono(26), fill=GREEN)
    d.line((66, 140, 1214, 140), width=2, fill="#373847")
    d.rounded_rectangle((64, 200, 588, 736), 22, fill="#1f202b", outline="#414356", width=2)
    d.text((112, 251), "Virtax snapshot", font=font(46, weight=640), fill=WHITE)
    d.text((112, 334), "ARM64  /  KVM", font=mono(24), fill=LILAC)
    d.text((112, 382), "vCPUs, RAM, disks, devices", font=font(30, "manrope"), fill=WHITE)
    d.line((112, 466, 540, 466), width=2, fill="#3b3c4a")
    d.text((112, 526), "VIRTIO-GPU  /  VIRGL", font=mono(24), fill=PEACH)
    d.text((112, 575), "Graphics journal", font=font(30, "manrope"), fill=WHITE)
    d.text((112, 627), "Virtual display", font=font(30, "manrope"), fill=WHITE)
    d.line((668, 277, 668, 659), fill="#828b9d", width=4)
    d.line((588, 468, 668, 468), fill="#828b9d", width=4)
    for i, ms in enumerate(data["restores_ms"]):
        y = 277 + i * 191
        d.line((668, y, 757, y), fill=GREEN, width=4)
        d.polygon(((765, y), (748, y - 10), (748, y + 10)), fill=GREEN)
        d.rounded_rectangle((777, y - 75, 1216, y + 75), 17, fill="#192e2d", outline="#305149", width=2)
        d.text((818, y - 42), f"Player {i + 1}", font=font(35), fill=WHITE)
        d.text((818, y + 16), f"Restored in {ms} ms", font=mono(24), fill=GREEN)
    return im


def panel(root, shot, neon):
    if shot.name == "restore-map":
        return restore_map(neon)
    if shot.name in ("case", "end"):
        return proof_frame(neon, shot.name == "end")
    if shot.name == "phones":
        im = Image.new("RGB", (1000, 876), "#0c0d13")
        for x, name in [(50, "phone"), (560, "queue")]:
            im.paste(Image.open(root / (name + ".png")), (x, 16))
            ImageDraw.Draw(im).rounded_rectangle((x - 2, 14, x + 391, 861), 16, outline="#414350", width=3)
        return im
    return Image.open(root / (shot.name + ".png"))


def composite(base, pic, full):
    if full:
        return fit(pic, WIDTH, HEIGHT)
    frame = base.copy()
    image = fit(pic, 1280, 880)
    x, y = 1216 - image.width // 2, 540 - image.height // 2
    if image.width >= 1150:
        ImageDraw.Draw(frame).rounded_rectangle(
            (x - 4, y - 4, x + image.width + 3, y + image.height + 3),
            radius=15,
            fill="#252632",
            outline="#3b3c47",
            width=2,
        )
    frame.paste(image, (x, y))
    return frame


def create(directory, output, *, draft=False):
    neon = read(directory / "neon/walkthrough.json")
    kit = read(directory / "kit/walkthrough.json")
    scene = storyboard(neon, kit)
    output.parent.mkdir(parents=True, exist_ok=True)
    contact = Image.new("RGB", (5 * 480, ((len(scene) + 4) // 5) * 270))
    command = [
        "ffmpeg",
        "-v",
        "error",
        "-y",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        "1920x1080",
        "-r",
        str(FPS),
        "-i",
        "-",
        "-an",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-preset",
        "medium",
        "-threads",
        "6",
        "-crf",
        "17",
        "-movflags",
        "+faststart",
        "-metadata",
        "title=Play This Moment",
        str(output),
    ]
    proc = None if draft else subprocess.Popen(command, stdin=subprocess.PIPE)
    duration = 0
    try:
        for count, shot in enumerate(scene):
            root = directory / shot.folder
            base = framing(shot, count, len(scene))
            clip = root / "clips" / shot.name
            times = []
            if not clip.exists():
                still = panel(root, shot, neon)
            else:
                items = read(clip / "frames.json")
                times = [t for t, _ in items]
            length = max(shot.seconds, times[-1] + 0.55 if times else 0)
            frames = round(length * FPS)
            duration += frames
            if duration > FPS * 178:
                raise ValueError("Recording exceeds the duration budget")
            sample = max(0, frames - 3)
            cached = -1
            for f in [sample] if draft else range(frames):
                if times:
                    elapsed = f / FPS - min(1.1, max(0.15, (length - times[-1]) * 0.3))
                    j = max(0, bisect.bisect_right(times, elapsed) - 1)
                    if j != cached:
                        still = Image.open(clip / items[j][1])
                else:
                    j = 0
                if j != cached:
                    composed = composite(base, still, shot.full)
                    if composed.size != (WIDTH, HEIGHT):
                        raise ValueError("Unexpected browser aspect ratio")
                    raw = composed.tobytes()
                    cached = j
                if f == sample:
                    contact.paste(fit(composed, 480, 270), ((count % 5) * 480, (count // 5) * 270))
                if proc:
                    proc.stdin.write(raw)
        print(f"Edited {len(scene)} scenes, {duration / FPS:.2f} seconds")
        contact.save(directory / "contact.jpg", quality=95)
    finally:
        if proc:
            proc.stdin.close()
            if proc.wait():
                raise RuntimeError("FFmpeg failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=ROOT / ".build/recording")
    parser.add_argument("--out", type=Path, default=ROOT / "docs/demo.mp4")
    parser.add_argument("--draft", action="store_true")
    args = parser.parse_args()
    create(args.input, args.out, draft=args.draft)
