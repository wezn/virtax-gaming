"""A plain Pygame event loop, with the same visible result as the other probes."""

import pygame as pg

pg.display.init()
screen = pg.display.set_mode((640, 360))
square = pg.Rect(308, 168, 24, 24)
buttons = {pg.K_LEFT: (-32, 0), pg.K_RIGHT: (32, 0), pg.K_UP: (0, -32), pg.K_DOWN: (0, 32)}
buttons.update({pg.K_a: (-32, 0), pg.K_r: (0, -32), pg.K_f: (32, 0), pg.K_s: (0, 32)})
buttons.update({pg.K_SPACE: (64, 0), pg.K_RETURN: (0, 64)})
while True:
    screen.fill((16, 32, 48))
    pg.draw.rect(screen, (240, 192, 64), square)
    pg.display.flip()
    event = pg.event.wait()
    if event.type == pg.QUIT:
        break
    if event.type == pg.KEYDOWN and event.key in buttons:
        square.move_ip(buttons[event.key])
