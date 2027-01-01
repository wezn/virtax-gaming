"""Screen a single, larger trial using measured costs. Never infer playable capacity."""

import json
import math
from dataclasses import asdict

from tools.launcher import capacity_host as host
from tools.launcher.capacity import MAX_PLAYERS, curve

# The original manual ladder remains available on a new host. Beyond it,
# require the preceding measurements as well as the live admission checks.
MANUAL_MAX = 4
CPU_LIMIT = 75


def counter(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError("Expected a nonnegative measurement")
    return value


def demand(run, count, cpus):
    """Add one average share. The scope already contains both relay and viewer."""
    cost = run["cost"]
    factor = count / run["requested"]
    scope = counter(cost["scope"]["cores"])
    trial = scope + sum(counter(row["cores"]) for row in cost["seats"])
    busy = counter(cost["cpu_pct"]["mean"])
    cpu_share = 100 * trial / cpus
    return {
        "cpu_pct": max(busy, cpu_share) + cpu_share * (factor - 1),
        "scope_cores": scope * factor,
        "scope_peak_mib": counter(run["playing"]["scope"]["peak_mib"]) * factor,
        "trial_cpu_pct": cpu_share * factor,
        **{key: counter(cost[key]["mean"]) * factor for key in ("gpu_pct", "encoder_pct", "decoder_pct")},
    }


def project(profile, count, runs):
    summary = curve(profile, runs)
    if (
        not 2 <= count <= MAX_PLAYERS
        or (summary["highest_repeatable"] or 0) < count - 1
        or any(p["players"] > count or p["passed"] < p["completed"] for p in summary["curve"])
    ):
        raise ValueError("Expected two clean passes at every preceding count")
    # A prior completion at the target size is direct evidence. Include
    # its costs without projecting another player on top of that run.
    completed = [r for r in runs if "stopped" not in r and r["requested"] >= count - 1]
    expected = completed[0]["build"]
    cpus = expected["cpu_count"]
    if type(cpus) is not int or cpus < 1:
        raise ValueError("Missing measured CPU count")
    costs = [r["cost"] for r in completed]
    rows = [demand(r, count, cpus) for r in completed]
    limits = {
        "cpu_pct": CPU_LIMIT,
        "scope_cores": 9,
        "scope_peak_mib": 5 * 1024,
        "gpu_pct": 80,
        "encoder_pct": 80,
        "decoder_pct": 80,
    }
    estimate = {k: max(counter(row[k]) for row in rows) for k in rows[0]}
    blocked = [k for k, limit in limits.items() if estimate[k] >= limit]
    reserves = {"available_mib": host.HOST_RESERVE, "shm_free_mib": 12 * 1024}
    minimum = {key: min(counter(cost[key]["min"]) for cost in costs) for key in reserves}
    for key, reserve in reserves.items():
        if minimum[key] < reserve + host.SESSION_RESERVE:
            blocked.append(key)
    return expected, {
        "source": "projection",
        "capacity": None,
        "profile": asdict(profile),
        "previous": count - 1,
        "prior_minimum": minimum,
        "requested": count,
        "estimated": {k: round(v, 3) for k, v in estimate.items()},
        "blocked": blocked,
    }


def read_step(profile, count, paths):
    try:
        return project(profile, count, [json.loads(p.read_text()) for p in paths])
    except (OSError, KeyError, TypeError, ValueError, ArithmeticError, AttributeError) as exc:
        raise host.Refused("expected matched, repeatable smaller trials and complete costs") from exc
