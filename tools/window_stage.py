"""Add a separate, verified package layer to the worker's offline Mesa stage."""

import hashlib
import importlib.util
import json
import re
import shutil
import tarfile
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from tools.stage import CHECKOUT, LAYERS, verify_stage, verify_windows


def prepare(path: Path, *, cache: Path | None = None, layer="windows"):
    requested = LAYERS[layer]
    try:
        return verify_windows(path, layer=layer)
    except RuntimeError:
        pass
    original = verify_stage(path)
    base = json.loads((path / "manifest.json").read_text())
    stamp = base["snapshot"]
    if not re.fullmatch(r"\d{8}T\d{6}Z", stamp):
        raise ValueError("Invalid Ubuntu snapshot in Mesa stage")
    script = CHECKOUT / "worker/gpu/tests/mesa_stage.py"
    if not script.is_file():
        raise RuntimeError("Set VIRTAX_SRC to the GPU worker checkout to stage window packages")
    spec = importlib.util.spec_from_file_location("mesa_stage", script)
    mesa = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mesa)

    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory(dir=path) as output:
        work, out = Path(tmp), Path(output)
        with tarfile.open(original) as source:
            source.extractall(work, filter="data")
        archive = work / "archive"
        apt = mesa.Apt(work / "apt", archive)
        # Reuse the worker's private APT configuration and dated, signed indices.
        # Only the extra .deb files go into this archive. The guest checks them
        # against the same indices without any network access.
        apt.run("update")
        required = apt.packages(
            "install",
            "--option=Acquire::ForceHash=SHA512",
            "--yes",
            "--print-uris",
            *mesa.RUNTIME,
            *requested,
        )
        packages = [(p, sha) for p, sha in required.items() if not (archive / p).exists()]
        if not packages:
            raise RuntimeError("No window dependencies found in the staged archive")
        extra = work / "windows/archive"

        def get(item):
            name, expected = item
            if name.parts[0] != "pool" or ".." in name.parts or name.suffix != ".deb":
                raise ValueError("Unexpected package path")
            if cache and (cache / name).is_file():
                (extra / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(cache / name, extra / name)
            else:
                mesa.fetch(f"https://snapshot.ubuntu.com/ubuntu/{stamp}", name, extra)
            if mesa.digest(extra / name, "sha512") != expected:
                raise RuntimeError(f"{name.name} does not match Ubuntu's signed index")

        print(f"Checking {len(packages)} {layer} packages from {stamp}", flush=True)
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(get, packages))
        tar = out / f"{layer}.tar"
        mesa.pack(extra.parent, tar)
        with tar.open("rb") as f:
            checksum = hashlib.file_digest(f, "sha256").hexdigest()
        manifest = {
            "base_sha256": base["guest_sha256"],
            "requested": requested,
            "sha256": checksum,
            "packages": sorted(p.name for p, _ in packages),
        }
        (out / f"{layer}.json").write_text(json.dumps(manifest, indent=2) + "\n")
        for name in (f"{layer}.tar", f"{layer}.json"):
            (out / name).replace(path / name)
    return verify_windows(path, layer=layer)
