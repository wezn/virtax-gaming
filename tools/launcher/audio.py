"""Optional low-bandwidth audio on the last hop to a library viewer."""

import ctypes as ct
import sys

SAMPLES = 480  # 10 ms at 48 kHz
PCM_HEADER = b"\x02\0"
SILENCE = PCM_HEADER + bytes(SAMPLES * 2 * 2)
OPUS_RESTRICTED_LOWDELAY = 2051


class Opus:
    """One encoder per connection. Keep the PCM audio path if libopus is missing."""

    def __init__(self):
        lib = ct.CDLL("libopus.so.0")
        lib.opus_encoder_get_size.argtypes = [ct.c_int]
        lib.opus_encoder_init.argtypes = [ct.c_void_p, ct.c_int32, ct.c_int, ct.c_int]
        lib.opus_encode.argtypes = [ct.c_void_p, ct.c_char_p, ct.c_int, ct.c_void_p, ct.c_int32]
        self.state = ct.create_string_buffer(lib.opus_encoder_get_size(2))
        if lib.opus_encoder_init(self.state, 48000, 2, OPUS_RESTRICTED_LOWDELAY):
            raise ValueError("Opus initialization failed")
        self.packet = ct.create_string_buffer(1276)
        self.encode = lib.opus_encode

    def compress(self, pcm):
        if len(pcm) != SAMPLES * 4 or sys.byteorder != "little":
            raise ValueError("Expected 480 little-endian stereo samples")
        size = self.encode(self.state, pcm, SAMPLES, self.packet, len(self.packet))
        if size <= 0:
            raise ValueError("Invalid Opus packet")
        return b"\x09" + self.packet[:size]


class Audio:
    """Only complete, known PCM frames are eligible for conversion or silence skipping."""

    def __init__(self):
        self.mode = "pcm"
        self.encoder = None
        self.unavailable = False
        self.quiet = 0

    def select(self, mode):
        if mode not in ("mute", "pcm", "opus") or mode == self.mode:
            return
        self.mode = mode
        self.encoder = None
        self.quiet = 0

    def frame(self, data):
        if not data.startswith(PCM_HEADER) or len(data) != len(SILENCE):
            return data
        if self.mode == "mute":
            return None
        # Flush the encoder's short lookahead before skipping digital silence.
        # The player's Web Audio clock restarts at the next audible packet.
        self.quiet = self.quiet + 1 if data == SILENCE else 0
        if self.quiet > 4:
            return None
        if self.mode == "opus" and not self.unavailable:
            try:
                if self.encoder is None:
                    self.encoder = Opus()
                return self.encoder.compress(data[2:])
            except (OSError, AttributeError, ValueError):
                self.unavailable = True
                self.encoder = None
        return data
