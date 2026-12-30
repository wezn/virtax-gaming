"""Bankshot. Swipe, tap or use the arrow keys to collect the three gold rings."""

import time
from functools import cache

import art
import pygame as pg
from table import ALL, BUMPERS, CENTER, FRAMES, RINGS, H, Pose, Table, W

BUTTONS = {pg.K_LEFT: (-1, 0), pg.K_RIGHT: (1, 0), pg.K_UP: (0, -1), pg.K_DOWN: (0, 1)}


class Game:
    def __init__(self):
        self.screen = pg.display.set_mode((W, H))
        pg.display.set_caption("Bankshot")
        self.table = Table()
        self.piece = art.puck()
        self.target = art.target()
        self.empty = art.empty_ring()
        self.trails = [art.trail(i) for i in range(7)]
        self.hits = [art.hit(i) for i in range(7)]
        self.sparks = [art.spark(i) for i in range(7)]
        self.lights = cache(art.lamps)
        self.felt = art.board()
        self.number = art.counter(0)
        self.lit = 0
        self.paint([Pose(*CENTER, 0, None)], 0)

    def paint(self, poses, frame):
        screen = self.screen
        screen.blit(self.felt, (0, 0))
        x, y, collected, _ = poses[frame]
        screen.blit(self.number, (1164, 6))
        screen.blit(self.lights(self.lit), (827, 17))
        for i, (tx, ty) in enumerate(RINGS):
            ring = self.empty if collected & (1 << i) else self.target
            screen.blit(ring, (tx - 76, ty - 76))
        for f in range(max(0, frame - 6), frame + 1):
            if frame == FRAMES - 1:
                break
            pose = poses[f]
            age = frame - f
            if pose.hit is not None:
                bx, by = BUMPERS[pose.hit]
                screen.blit(self.hits[age], (bx - 70, by - 70))
            change = pose.collected ^ (poses[f - 1].collected if f else self.lit)
            for i, (tx, ty) in enumerate(RINGS):
                if change & (1 << i):
                    screen.blit(self.sparks[age], (tx - 76, ty - 76))
        # The tail shows incoming momentum without predicting the next shot.
        for age in range(min(6, frame), 0, -1):
            p = poses[frame - age]
            screen.blit(self.trails[age], (p.x - 20, p.y - 20))
        screen.blit(self.piece, (x - 48, y - 48))
        if collected == ALL and frame == FRAMES - 1:
            screen.blit(art.banner(self.table.shots), (325, 315))
        pg.display.flip()

    def shoot(self, direction):
        if self.table.collected == ALL:
            self.number, self.lit = art.counter(0), 0
        poses = self.table.shoot(*direction)
        start = time.perf_counter()
        i = 0
        while i < FRAMES:
            if i == FRAMES - 1:
                self.number = art.counter(self.table.shots)
                self.lit = self.table.collected
            self.paint(poses, i)
            if i == FRAMES - 1:
                break
            i += 1
            # A busy display can skip a picture without changing the physics.
            elapsed = time.perf_counter() - start
            i = min(FRAMES - 1, max(i, int(elapsed * 60)))
            time.sleep(max(0, start + i / 60 - time.perf_counter()))

    def play(self):
        pressed = None
        while True:
            event = pg.event.wait()
            if event.type == pg.QUIT:
                return
            if event.type == pg.KEYDOWN and event.key in BUTTONS and pressed is None:
                self.shoot(BUTTONS[event.key])
            elif event.type == pg.MOUSEBUTTONDOWN and event.button == 1:
                pressed = event.pos
                board = self.screen.copy()
            elif event.type == pg.MOUSEMOTION and pressed is not None:
                self.screen.blit(board, (0, 0))
                pg.draw.line(self.screen, art.NAVY, pressed, event.pos, 6)
                pg.draw.line(self.screen, art.PAPER, pressed, event.pos, 3)
                pg.draw.circle(self.screen, art.PAPER, pressed, 6)
                pg.draw.circle(self.screen, art.MINT, event.pos, 9, 3)
                pg.display.flip()
            elif event.type == pg.MOUSEBUTTONUP and event.button == 1 and pressed is not None:
                if self.screen.get_rect().collidepoint(event.pos):
                    self.shoot(self.table.aim(pressed, event.pos))
                else:
                    self.screen.blit(board, (0, 0))
                    pg.display.flip()
                pressed = None
            elif pressed is not None and (
                event.type == pg.WINDOWFOCUSLOST or (event.type == pg.KEYDOWN and event.key == pg.K_ESCAPE)
            ):
                pressed = None
                self.screen.blit(board, (0, 0))
                pg.display.flip()


if __name__ == "__main__":
    pg.display.init()
    pg.font.init()
    try:
        Game().play()
    finally:
        pg.quit()
