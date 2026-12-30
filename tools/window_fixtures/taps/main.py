"""A 4:3 game with side bars on the monitor. Only a complete click moves the square."""

import pygame as pg

pg.display.init()
screen = pg.display.set_mode((480, 360))
square = pg.Rect(228, 168, 24, 24)
pressed = None
while True:
    screen.fill((16, 32, 48))
    pg.draw.rect(screen, (240, 192, 64), square)
    pg.display.flip()
    event = pg.event.wait()
    if event.type == pg.QUIT:
        break
    if event.type == pg.MOUSEBUTTONDOWN and event.button == 1:
        pressed = event.pos
    if event.type == pg.MOUSEBUTTONUP and event.button == 1 and pressed == event.pos:
        square.center = event.pos
        pressed = None
    if event.type == pg.KEYDOWN and event.key == pg.K_a:
        square.move_ip(-32, 0)
