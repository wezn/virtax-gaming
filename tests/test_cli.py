"""Run exported, non-executable JSON through the same entry point a build would use."""

import json
import os
import subprocess

import pytest

from serve.game import ROOT


@pytest.mark.parametrize(("rule", "expected"), [("original", 1), ("patched", 0), ("compare", 0)])
def test_exported_case_relative_to_caller(tmp_path, rule, expected):
    path = tmp_path / "reported.json"
    path.write_bytes((ROOT / "docs/evidence/neon/download.json").read_bytes())
    process = subprocess.run(
        [ROOT / "ptm", "check", path.name, "--preview", "--rule", rule],
        cwd=tmp_path,
        capture_output=True,
        timeout=60,
        env={**os.environ, "QUAY_FAST": "1"},
    )
    assert process.returncode == expected, process.stderr.decode()
    value = json.loads(process.stdout)
    assert value["engine"] == "Software replay"
    if rule != "patched":
        assert value["original"]["outcome"] == "escaped"
        assert not value["original"]["passed"]
    if rule != "original":
        assert value["patched"]["passed"]
        assert value["patched"]["blocked"] == 19


def test_malformed_case_never_becomes_a_success_or_an_assertion_failure(tmp_path):
    path = tmp_path / "invalid.json"
    path.write_text('{"format":"unknown"}')
    process = subprocess.run(
        [ROOT / "ptm", "check", path.name, "--preview"], cwd=tmp_path, capture_output=True, timeout=20
    )
    assert process.returncode == 2
    assert b"neon-quay.gate/v1" in process.stderr
