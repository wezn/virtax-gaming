"""On-demand VM counters for the active player's performance panel."""

import struct

# Aggregate across the guest's vCPUs. Guest and guest_nice are already
# counted in user and nice. Count idle and iowait as time outside the game.
READ_USAGE = """awk '
$1 == "cpu" {
    busy = $2 + $3 + $4 + $7 + $8
    total = busy + $5 + $6 + $9
}
$1 == "MemAvailable:" { avail = $2 }
$1 == "MemTotal:" { mem = $2 }
END { printf "%.0f %.0f %d %d\\n", busy, total, mem, avail }
' /proc/stat /proc/meminfo"""


class Usage:
    """Per-viewer baseline. A pause, unsubscribe or new VM starts a new interval."""

    def __init__(self):
        self.enabled = False
        self.previous = None
        self.due = 0

    def select(self, enabled):
        if enabled != self.enabled:
            self.enabled = enabled
            self.previous = None

    def packet(self, row):
        busy, total, memory, available = map(int, row.split())
        if not 0 <= busy <= total or not memory or not 0 <= available <= memory <= 65535 * 1024:
            raise ValueError("Invalid VM counters")
        percent = 255  # Need a second reading for a CPU interval.
        if self.previous is not None:
            old_busy, old_total = self.previous
            if total > old_total and 0 <= busy - old_busy <= total - old_total:
                percent = round(100 * (busy - old_busy) / (total - old_total))
        self.previous = busy, total
        return struct.pack("<BBH", 13, percent, round((memory - available) / 1024))
