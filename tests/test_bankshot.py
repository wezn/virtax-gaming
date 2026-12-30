"""Exercise the ordinary Pygame example's physics without a display or a solution file."""

import random
from copy import copy
from math import hypot

from examples.bankshot.table import (
    ALL,
    BOTTOM,
    BUMPER,
    BUMPERS,
    FRAMES,
    LEFT,
    PUCK,
    RIGHT,
    TOP,
    Table,
)

DIRECTIONS = ((-1, 0), (0, -1), (1, 0), (0, 1))


def test_puck_does_not_cross_a_wall_or_bumper():
    rng = random.Random(407)
    game = Table()
    for _ in range(500):
        poses = game.shoot(*rng.choice(DIRECTIONS))
        assert len(poses) == FRAMES
        for x, y, _, _ in poses:
            assert LEFT + PUCK <= x <= RIGHT - PUCK and TOP + PUCK <= y <= BOTTOM - PUCK
            assert all(hypot(x - bx, y - by) >= PUCK + BUMPER - 1 for bx, by in BUMPERS)


def test_players_can_clear_the_table_from_any_opening_direction():
    # Discover a win from each opening without encoding a preferred move list.
    for direction in DIRECTIONS:
        start = Table()
        start.shoot(*direction)
        layer = [start]
        for _ in range(10):
            nodes = {}
            for game in layer:
                for step in DIRECTIONS:
                    trial = copy(game)
                    trial.shoot(*step)
                    slot = int(trial.x / 32), int(trial.y / 32), int(trial.vx / 4), int(trial.vy / 4)
                    nodes[slot, trial.collected] = trial
            win = next((t for t in nodes.values() if t.collected == ALL), None)
            if win:
                break
            layer = sorted(nodes.values(), key=lambda t: -t.collected.bit_count())[:2500]
        assert win and win.shots > 1
        win.shoot(*direction)
        assert win == start
