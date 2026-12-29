"""Advisory capacity for private saves. Writers still check the limits under lock."""

import os
import shutil
from dataclasses import dataclass

from . import history, library, results
from .sizing import POINT_GIB
from .storage import GIB, gib_setting, private, record_count

GAUGES = {
    "results_slots_free": "Unused playtest batch slots, including the cost of unreadable files.",
    "results_space_bytes": "Free bytes above the reserve on the results filesystem.",
    "results_capacity_low": "Results storage is low or could not be checked.",
    "history_slots_free": "Unused slots for completed test reports.",
    "history_space_bytes": "Free bytes above the reserve on the test history filesystem.",
    "history_capacity_low": "Test history storage is low or could not be checked.",
    "library_available_bytes": "Bytes available for saved GPU games after quota and reserve.",
}


def location(root, *folders):
    """Find the filesystem a save would use. Leave unused directories absent."""
    private(root)
    path = root
    for folder in folders:
        if not folder.exists() and not folder.is_symlink():
            break
        private(folder)
        path = folder
    if not os.access(path, os.W_OK | os.X_OK):
        raise PermissionError("Storage unavailable")
    return path


@dataclass(frozen=True)
class Records:
    slots: int | None
    space: int | None
    warning: str

    @classmethod
    def measure(cls, name, folders, limit, maximum, reserve, threshold, singular, plural):
        try:
            dest = location(results.FOLDER.parent, *folders)
            count = record_count(dest) if dest == folders[-1] else 0
            slots = max(0, limit - count)
            space = max(0, shutil.disk_usage(dest).free - reserve)
        except (OSError, ValueError):
            return cls(None, None, f"Cannot check {name} storage")
        warning = ""
        if not slots:
            warning = f"{name} storage is full"
        elif space < maximum:
            warning = f"Insufficient disk space for {name}"
        elif slots <= threshold:
            warning = f"{name} can hold {slots} more {singular if slots == 1 else plural}"
        elif space < threshold * maximum:
            warning = f"Low disk space for {name}"
        return cls(slots, space, warning)


@dataclass(frozen=True)
class Capacity:
    batches: Records
    checks: Records
    archives: int | None
    archive_warning: str

    @classmethod
    def measure(cls, reserve, hardware):
        folder = results.FOLDER
        batches = Records.measure(
            "Results", [folder], results.MAX_SETS, results.MAX_SIZE, reserve, 8, "batch", "batches"
        )
        checks = Records.measure(
            "Test history",
            [folder, folder / "checks"],
            history.MAX_RUNS,
            history.MAX_SIZE,
            reserve,
            4,
            "report",
            "reports",
        )
        available, warning = None, ""
        if hardware:
            try:
                dest = location(library.LIBRARY.parent, library.LIBRARY)
                if dest == library.LIBRARY:
                    available = library.usage()["available"]
                else:
                    available = max(
                        0, min(gib_setting("PTM_LIBRARY_GIB", 64), shutil.disk_usage(dest).free - reserve)
                    )
                if available < POINT_GIB * GIB:
                    warning = "Low space for saved GPU games"
            except (OSError, ValueError):
                warning = "Cannot check saved game storage"
        return cls(batches, checks, available, warning)

    def metrics(self):
        return {
            "results_slots_free": self.batches.slots,
            "results_space_bytes": self.batches.space,
            "results_capacity_low": bool(self.batches.warning),
            "history_slots_free": self.checks.slots,
            "history_space_bytes": self.checks.space,
            "history_capacity_low": bool(self.checks.warning),
            "library_available_bytes": self.archives,
        }
