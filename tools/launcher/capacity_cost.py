"""Compare measured VM phases without adding overlapping memory or CPU counters."""

from statistics import mean


def aggregate(values, combine=sum):
    """An incomplete total must not make a service look cheaper."""
    numbers = list(values)
    if not numbers or None in numbers:
        return None
    return combine(numbers)


def group_cost(snapshots, intervals, seconds, *, services=False):
    """Account for all processes in a group, over each group's own interval."""

    def total(key, source):
        return aggregate(row.get(key) for row in source)

    def cores(key):
        def ratio(row):
            value = row.get(key)
            elapsed = row.get("seconds", seconds)
            if value is not None and elapsed and elapsed > 0:
                return value / elapsed
            return None

        return aggregate(map(ratio, intervals))

    incomplete = any(row.get("unreadable") != 0 for row in snapshots)
    result = {"cores": total("cores", intervals)}
    for key in ("pss_mib", "private_mib", "shared_pss_mib"):
        result[key] = None if incomplete else total(key, snapshots)
    for key in ("reads_mib", "writes_mib"):
        result[key] = None if incomplete else total(key, intervals)
    if services:
        for key in ("charged_mib", "tmpfs_mib", "anon_mib", "other_file_mib", "encoder_processes"):
            result[key] = total(key, snapshots)
        result["encoder_cores"] = cores("encoder_cpu_s")
        result["vmm_cores"] = cores("vmm_cpu_s")
    return result


def phase_costs(completed):
    """Total each trial separately, then average only trials that observed this phase."""
    result = {}
    for phase in ("preloaded", "playing", "paused", "paused_late"):
        groups = {"services": [], "viewer": [], "relay": []}
        peaks = []
        for run in completed:
            if phase not in run:
                continue
            snapshot = run[phase]
            # Earlier reports recorded resting snapshots without rates.
            interval = run["cost"] if phase == "playing" else snapshot.get("cost", {})
            seats = snapshot["seats"]
            costs = interval.get("seats", [{} for _ in seats])
            expected = "paused" if phase == "paused_late" else phase
            if (
                snapshot.get("phase", expected) != expected
                or len(seats) != run["requested"]
                or len(costs) != run["requested"]
            ):
                raise ValueError("Incomplete VM phase measurements")
            seconds = interval.get("seconds")
            groups["services"].append(group_cost(seats, costs, seconds, services=True))
            for key in ("viewer", "relay"):
                groups[key].append(group_cost([snapshot.get(key, {})], [interval.get(key, {})], seconds))
            # Neither per-cgroup peaks nor overlapping stall times are additive.
            peaks.append(
                {
                    "max_service_peak_mib": aggregate((seat.get("peak_mib") for seat in seats), max),
                    **{
                        "max_service_" + key: aggregate((row.get(key) for row in costs), max)
                        for key in ("cpu_stall_pct", "io_stall_pct", "throttle_ms")
                    },
                    **{
                        "peak_" + key: interval.get(key, {}).get("max")
                        for key in ("gpu_pct", "encoder_pct", "decoder_pct", "gpu_c", "zone_c")
                    },
                }
            )
        if not peaks:
            continue

        def combine(rows, method):
            totals = {}
            for key in rows[0]:
                value = aggregate((row[key] for row in rows), method)
                totals[key] = round(value, 3) if value is not None else None
            return totals

        result[phase] = {
            "observations": len(peaks),
            **{key: combine(rows, mean) for key, rows in groups.items()},
            **combine(peaks, max),
        }
    return result
