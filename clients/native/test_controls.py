from tools.gamecast import KEYS
from tools.launcher.flight_vm import KEYS as FLIGHT

from .controls import KEYS as SCAN
from .controls import Controls

REST = (0, 0, False, False, False)
BOOST = (0, 0, True, False, False)


def test_physical_keys_owners_and_focus():
    assert set(SCAN.values()) == set(KEYS)
    pad = Controls("slipstream", 720)
    assert pad.pad(BOOST, 1) == []
    assert pad.pad(REST, 2) == []
    assert pad.keyboard(44, True) == [["key", "Space", True, 1]]
    assert pad.keyboard(44, True) == []
    assert pad.pad(BOOST, 3) == []
    assert pad.keyboard(44, False) == []
    assert pad.pad(None, 4) == [["key", "Space", False, 2]]
    assert pad.pad((1, 0, True, True, False), 5) == []
    assert pad.pad(REST, 6) == []
    assert pad.pad((1, 0, True, True, False), 7) == [
        ["key", "ArrowRight", True, 3],
        ["key", "Space", True, 4],
        ["key", "KeyR", True, 5],
    ]
    assert pad.focus(False) == [["release"]]
    assert pad.keyboard(44, True) == pad.pad(BOOST, 8) == []
    pad.focus(True)
    assert pad.pad(BOOST, 9) == pad.keyboard(44, False) == []
    assert {k for s in SCAN for _, k, *_ in pad.keyboard(s, True)} == set(FLIGHT)


def test_mouse_geometry_tracks_monitor_through_scaling():
    inputs = Controls("imported", 1080)
    assert inputs.move(400, 300, 1, 2, 800, 600) == [["point", 960, 540]]
    assert inputs.move(1, 1, 2, 3, 800, 600) == []
    assert inputs.button(0, True, 0, 0, 800, 600) == []
    assert inputs.button(0, True, 0, 75, 800, 600) == [["point", 0, 0], ["button", 0, True]]
    assert inputs.button(0, False, -1, -1, 800, 600) == [["button", 0, False]]
    inputs.locked = True
    assert inputs.move(-1, -1, 4096, -3, 800, 600) == [["move", 4096, -3]]
    assert inputs.move(1, 1, 4097, 0, 800, 600) == []
    assert inputs.focus(False) == [["release"]]
    assert not inputs.locked
    assert inputs.move(400, 300, 1, 2, 800, 600) == []


def test_aim_controller_motion_independent_of_poll_rate():
    def distance(ticks):
        inputs = Controls("range", 1080)
        inputs.pad(REST, 0)
        events = [event for t in ticks for event in inputs.pad((0.5, 0.8, False, False, False), t / 1000)]
        return sum(d[1] for d in events), sum(d[2] for d in events)

    assert distance([4, 8, 12, 16]) == distance([16])
    inputs = Controls("range", 1080)
    assert inputs.move(1, 1, 256, 0, 800, 600) == [["move", 256, 0]]
    assert inputs.move(1, 1, 257, 0, 800, 600) == []
    inputs.pad(REST, 0)
    assert inputs.pad(BOOST, 0.004) == [["button", 0, True]]
    assert inputs.button(0, True, 400, 300, 800, 600) == []
    assert inputs.pad(None, 0.01) == []
    assert inputs.button(0, False, 400, 300, 800, 600) == [["button", 0, False]]


def test_guest_can_switch_between_menu_and_aim_before_a_cursor_hint_arrives():
    from tools.gamecast import Input

    class Guest(Input):
        def __init__(self):
            self.motion_received = []
            self.hidden = False

        def cursor_hidden(self):
            return self.hidden

        def motion(self, relative, x, y):
            self.motion_received.append((relative, x, y))

        def flush(self):
            pass

    guest = Guest()
    inputs = Controls("imported", 1080)
    inputs.automatic = True

    def move(dx, dy):
        (event,) = inputs.move(400, 300, dx, dy, 800, 600)
        guest.event(event)

    move(120, 55)
    assert guest.motion_received == [(False, 960, 540)]
    guest.hidden = True
    move(2, -1)  # No camera travel before the user clicks.
    point, button = inputs.button(0, True, 400, 300, 800, 600)
    assert button == ["button", 0, True]
    guest.event(point)
    assert len(guest.motion_received) == 1
    move(3, -2)
    assert guest.motion_received[-1] == (True, 3, -2)
    move(257, 0)
    assert inputs.move(3, 1, 4, -1, 800, 600) == []  # Letterbox
    move(4, 1)
    assert len(guest.motion_received) == 2
    move(-1, 1)
    assert guest.motion_received[-1] == (True, -1, 1)
    guest.hidden = False
    move(-10, 6)
    assert guest.motion_received[-1] == (False, 960, 540)
    guest.hidden = True
    assert inputs.focus(False) == [["release"]]
    inputs.focus(True)
    move(1, 1)
    move(2, 1)
    assert len(guest.motion_received) == 4
