extends Node2D

var pos = Vector2(308, 168)

func _unhandled_input(event):
    if event is InputEventKey and event.pressed and not event.echo:
        match event.keycode:
            KEY_LEFT: pos.x -= 32
            KEY_RIGHT: pos.x += 32
            KEY_UP: pos.y -= 32
            KEY_DOWN: pos.y += 32
        queue_redraw()

func _draw():
    draw_rect(Rect2(0, 0, 640, 360), Color8(16, 32, 48))
    draw_rect(Rect2(pos, Vector2(24, 24)), Color8(240, 192, 64))
