"""Map physical SDL scancodes and a standard controller to VM game inputs."""

import math

# SDL_Scancode uses USB usage page 0x07. The guest expects DOM physical codes.
KEYS = {
    **{4 + i: f"Key{k}" for i, k in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZ")},
    **{30 + i: f"Digit{k}" for i, k in enumerate("1234567890")},
    **{58 + i: f"F{i + 1}" for i in range(12)},
    40: "Enter",
    41: "Escape",
    42: "Backspace",
    43: "Tab",
    44: "Space",
    45: "Minus",
    46: "Equal",
    47: "BracketLeft",
    48: "BracketRight",
    49: "Backslash",
    51: "Semicolon",
    52: "Quote",
    53: "Backquote",
    54: "Comma",
    55: "Period",
    56: "Slash",
    57: "CapsLock",
    73: "Insert",
    74: "Home",
    75: "PageUp",
    76: "Delete",
    77: "End",
    78: "PageDown",
    79: "ArrowRight",
    80: "ArrowLeft",
    81: "ArrowDown",
    82: "ArrowUp",
    88: "NumpadEnter",
    224: "ControlLeft",
    225: "ShiftLeft",
    226: "AltLeft",
    228: "ControlRight",
    229: "ShiftRight",
    230: "AltRight",
}
FLIGHT = {
    "KeyW",
    "KeyA",
    "KeyS",
    "KeyD",
    "KeyR",
    "Space",
    "ArrowLeft",
    "ArrowRight",
    "ArrowUp",
    "ArrowDown",
}


class Controls:
    def __init__(self, key, height):
        self.flight = key == "slipstream"
        self.range = key == "range"
        self.width, self.height = height * 16 // 9, height
        self.focused = True
        self.held = {}
        self.sequence = 0
        self.locked = False
        self.automatic = self.aim = self.anchored = False
        self.reset_pad()

    def reset_pad(self):
        self.neutral = True
        self.last = None
        self.dx = self.dy = 0

    def release(self):
        self.held.clear()
        self.aim = self.anchored = False
        self.reset_pad()
        return [["release"]]

    def focus(self, enabled):
        self.focused = enabled
        if not enabled:
            self.locked = False
            return self.release()
        return []

    def hold(self, source, kind, code, down):
        if not self.focused or (self.flight and (kind != "key" or code not in FLIGHT)):
            return []
        item = kind, code
        owners = self.held.get(item)
        if down:
            if owners:
                owners.add(source)
                return []
            self.held[item] = {source}
        else:
            if not owners or source not in owners:
                return []
            owners.remove(source)
            if owners:
                return []
            del self.held[item]
        event = [kind, code, down]
        if self.flight:
            self.sequence = self.sequence % 0xFFFFFFFF + 1
            event.append(self.sequence)
        return [event]

    def keyboard(self, scancode, down):
        if key := KEYS.get(scancode):
            return self.hold("keyboard", "key", key, down)
        return []

    def point(self, x, y, w, h):
        # Match the letterboxed viewport in media.c. The coordinate space
        # never changes when the encoder switches to a smaller picture.
        rw = min(w, h * self.width // self.height)
        rh = min(h, w * self.height // self.width)
        x -= (w - rw) // 2
        y -= (h - rh) // 2
        if not (0 <= x < rw and 0 <= y < rh):
            return None
        return x * self.width // rw, y * self.height // rh

    def move(self, x, y, dx, dy, w, h):
        if self.flight or not self.focused:
            return []
        if self.locked or self.range:
            if (dx or dy) and max(abs(dx), abs(dy)) <= (4096 if self.locked else 256):
                return [["move", dx, dy]]
            return []
        position = self.point(x, y, w, h)
        if not position:
            self.anchored = False
            return []
        return [self.pointer(position, dx, dy)]

    def pointer(self, position, dx=0, dy=0):
        if not self.automatic:
            return ["point", *position]
        # Let the guest choose using its actual cursor state. A cursor hint
        # can arrive after a menu opens or closes. Never derive camera
        # travel from scaled window coordinates, a warp or a re-entry.
        if not (self.aim and self.anchored) or max(abs(dx), abs(dy)) > 256:
            dx = dy = 0
        self.anchored = True
        return ["point", *position, dx, dy]

    def button(self, code, down, x, y, w, h):
        if self.flight or not self.focused or code not in (0, 1, 2):
            return []
        events = []
        if down and not self.locked:
            position = self.point(x, y, w, h)
            if not position:
                self.anchored = False
                return []
            if not self.range:
                self.aim = True
                events.append(self.pointer(position))
        return events + self.hold("mouse", "button", code, down)

    def pad(self, state, now):
        if not self.focused or not (self.flight or self.range):
            return []
        events = []
        if state is None:
            self.reset_pad()
            for kind, code in list(self.held):
                events += self.hold("pad", kind, code, False)
            return events
        x, y, primary, reset, back = state
        length = math.hypot(x, y)
        dt = 0 if self.last is None else min(32, (now - self.last) * 1000)
        self.last = now
        if self.neutral:
            self.neutral = length > 0.18 or primary or reset or back
            return []
        if back:
            return [["leave"]]
        if self.flight:
            for key, down in (
                ("ArrowLeft", x < -0.3),
                ("ArrowRight", x > 0.3),
                ("ArrowUp", y < -0.3),
                ("ArrowDown", y > 0.3),
            ):
                events += self.hold("pad", "key", key, down)
        elif length > 0.18:
            rate = ((min(length, 1) - 0.18) / 0.82) ** 2 * 1.35 * dt / length
            self.dx += x * rate
            self.dy += y * rate
            mx, my = int(self.dx), int(self.dy)
            if mx or my:
                events.append(["move", mx, my])
            self.dx -= mx
            self.dy -= my
        else:
            self.dx = self.dy = 0
        kind, code = ("key", "Space") if self.flight else ("button", 0)
        events += self.hold("pad", kind, code, primary)
        events += self.hold("pad", "key", "KeyR", reset)
        return events
