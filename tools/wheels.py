"""Select and verify native runtime wheels for an offline release on the build host."""

import hashlib
import re
import subprocess
import tempfile
import tomllib
from pathlib import Path
from urllib.request import urlopen

from packaging.requirements import Requirement
from packaging.tags import sys_tags
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version

from serve.game import ROOT

CACHE = ROOT / ".build/runtime-wheels"


def requirements():
    # Let uv resolve the runtime graph, including transitive markers, from the exact lock.
    exported = subprocess.check_output(
        [
            "uv",
            "export",
            "--locked",
            "--offline",
            "--no-config",
            "--quiet",
            "--no-dev",
            "--no-emit-project",
            "--no-header",
            "--no-annotate",
            "--no-hashes",
        ],
        cwd=ROOT,
        text=True,
    )
    return [Requirement(line) for line in exported.splitlines() if line.strip()]


def select(lock, deps, tags):
    preferences = {tag: i for i, tag in enumerate(tags)}
    chosen = {}
    for dep in deps:
        if dep.marker and not dep.marker.evaluate():
            continue
        name = canonicalize_name(dep.name)
        matches = [
            p
            for p in lock["package"]
            if p["name"] == name
            and p["version"] in dep.specifier
            and p["source"] == {"registry": "https://pypi.org/simple"}
        ]
        if dep.url or len(matches) != 1 or name in chosen:
            raise ValueError(f"Expected one locked PyPI package for {name}")
        package = matches[0]
        options = []
        for wheel in package.get("wheels", []):
            url = wheel["url"]
            if not re.fullmatch(
                r"https://files\.pythonhosted\.org/packages/(?:[a-f0-9]+/)+[\w.+-]+\.whl", url
            ):
                raise ValueError(f"Invalid wheel URL for {name}")
            filename = url.rsplit("/", 1)[1]
            dist, version, _, supported = parse_wheel_filename(filename)
            if dist != name or version != Version(package["version"]):
                raise ValueError(f"Wheel identity mismatch for {name}")
            ranks = [preferences[t] for t in supported if t in preferences]
            if ranks:
                options.append((min(ranks), filename, wheel))
        if not options:
            raise ValueError(f"No compatible locked wheel for {name} on this machine")
        _, filename, wheel = min(options, key=lambda row: row[:2])
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", wheel["hash"]) or not 0 < wheel["size"] <= 128 << 20:
            raise ValueError(f"Missing or invalid wheel size or SHA-256 for {name}")
        chosen[name] = (package["version"], filename, wheel)
    if not chosen:
        raise ValueError("Empty runtime dependency list")
    return chosen


def fetch(cache, filename, wheel, download):
    path = cache / filename
    if path.is_symlink():
        raise ValueError(f"Symlink in wheel cache: {filename}")
    cached = path.is_file()
    if cached:
        with path.open("rb") as f:
            raw = f.read(wheel["size"] + 1)
    elif download:
        with urlopen(wheel["url"], timeout=45) as response:
            raw = response.read(wheel["size"] + 1)
    else:
        raise ValueError(f"Missing cached wheel: {filename}")
    if len(raw) != wheel["size"] or "sha256:" + hashlib.sha256(raw).hexdigest() != wheel["hash"]:
        raise ValueError(f"Locked wheel verification failed: {filename}")
    if not cached:
        cache.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            new = Path(tmp) / filename
            new.write_bytes(raw)
            new.replace(path)
    return raw


def bundle(lock_bytes, cache=CACHE, download=True):
    packages = select(tomllib.loads(lock_bytes.decode()), requirements(), sys_tags())
    result = {}
    pins = []
    for name, (version, filename, wheel) in sorted(packages.items()):
        result["wheelhouse/" + filename] = fetch(cache, filename, wheel, download)
        pins.append(f"{name}=={version} --hash={wheel['hash']}\n")
    result["wheelhouse/requirements.txt"] = "".join(pins).encode()
    return result
