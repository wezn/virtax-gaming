"""Use the worker's per-operation budgets to estimate the cost of opening a room."""

from dataclasses import dataclass

from .admission import MAX_SEATS
from .storage import GIB

GUEST_GIB = 2
POINT_GIB = 3


class InsufficientCapacity(RuntimeError):
    pass


@dataclass(frozen=True)
class RoomBudget:
    seats: int
    reserve: int
    # Before boot, budget for the source guest. A protected room has both
    # checkpoints on disk already. A fresh room needs the initial and shared points.
    source: bool = False
    captures: int = 0

    @property
    def memory(self):
        return (self.seats + self.source + 1) * GIB

    @property
    def disk(self):
        return self.reserve + ((self.seats + self.source) * GUEST_GIB + self.captures * POINT_GIB) * GIB

    def capacity(self, available, free):
        """Seats that fit after reserving the source, captures and worker headroom."""
        memory = available // GIB - 1 - self.source
        disk = (free - self.reserve - self.captures * POINT_GIB * GIB) // (GUEST_GIB * GIB) - self.source
        return max(0, min(MAX_SEATS, memory, disk))

    def check(self, available, free):
        if self.capacity(available, free) < self.seats:
            need = []
            if available < self.memory:
                need.append(f"{self.memory // GIB} GiB available memory")
            if free < self.disk:
                need.append(f"{self.disk // GIB} GiB free disk including the reserve")
            raise InsufficientCapacity(
                f"Budget for {self.seats} seats requires {' and '.join(need)}. "
                "Free resources or configure fewer seats."
            )
