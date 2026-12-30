"""Fixed-step puck physics, independent of display speed and wall time."""

from dataclasses import dataclass
from math import hypot
from typing import NamedTuple

W, H = 1280, 720
LEFT, TOP, RIGHT, BOTTOM = 60, 134, 1220, 670
CORNER = 58
PUCK = 26
BUMPER = 46
RING = 48
CENTER = ((LEFT + RIGHT) // 2, (TOP + BOTTOM) // 2)
RINGS = ((210, 249), (1070, 249), (640, 575))
BUMPERS = ((640, 242), (357, 449), (923, 449))
ALL = (1 << len(RINGS)) - 1
FRAMES = 18
FULL_PUSH = 240


class Pose(NamedTuple):
    x: int
    y: int
    collected: int
    hit: int | None


@dataclass
class Table:
    x: float = CENTER[0]
    y: float = CENTER[1]
    vx: float = 0
    vy: float = 0
    collected: int = 0
    shots: int = 0

    def aim(self, start, end):
        """Swipe anywhere to set power, or tap a target relative to the puck."""
        if start == end:
            start = CENTER if self.collected == ALL else (self.x, self.y)
        dx, dy = end[0] - start[0], end[1] - start[1]
        scale = max(FULL_PUSH, hypot(dx, dy))
        return dx / scale, dy / scale

    def reflect(self, nx, ny, bounce):
        approach = self.vx * nx + self.vy * ny
        if approach < 0:
            self.vx -= (1 + bounce) * approach * nx
            self.vy -= (1 + bounce) * approach * ny

    def cushions(self):
        # The playable region is a rectangle with four circular corners.
        dx = self.x - min(RIGHT - CORNER, max(LEFT + CORNER, self.x))
        dy = self.y - min(BOTTOM - CORNER, max(TOP + CORNER, self.y))
        d = hypot(dx, dy)
        if d > CORNER - PUCK:
            nx, ny = dx / d, dy / d
            overlap = d - (CORNER - PUCK)
            self.x -= nx * overlap
            self.y -= ny * overlap
            self.reflect(nx, ny, 0.93)

    def shoot(self, dx, dy):
        if self.collected == ALL:
            self.x, self.y = CENTER
            self.vx = self.vy = self.shots = self.collected = 0
        self.shots += 1
        self.vx = self.vx * 0.72 + dx * 18
        self.vy = self.vy * 0.72 + dy * 18
        speed = hypot(self.vx, self.vy)
        if speed > 25:
            self.vx *= 25 / speed
            self.vy *= 25 / speed
        poses = []
        for _ in range(FRAMES):
            hit = None
            # Three short steps catch glancing impacts between two pictures.
            for _ in range(3):
                self.x += self.vx / 3
                self.y += self.vy / 3
                self.cushions()
                for i, (x, y) in enumerate(BUMPERS):
                    ox, oy = self.x - x, self.y - y
                    d = hypot(ox, oy)
                    if 0 < d < BUMPER + PUCK:
                        self.x = x + ox / d * (BUMPER + PUCK)
                        self.y = y + oy / d * (BUMPER + PUCK)
                        self.reflect(ox / d, oy / d, 1.05)
                        hit = i
                for i, (x, y) in enumerate(RINGS):
                    if hypot(self.x - x, self.y - y) <= RING + PUCK:
                        self.collected |= 1 << i
            self.vx *= 0.98
            self.vy *= 0.98
            poses.append(Pose(round(self.x), round(self.y), self.collected, hit))
        return poses
