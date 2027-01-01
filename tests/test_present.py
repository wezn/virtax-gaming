import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HEADERS = (ROOT / ".build/venus-gamecast/deps/usr/include", Path("/usr/include"))


def test_vertical_sync_is_paced_without_waiting_for_the_display(tmp_path):
    include = next((path for path in HEADERS if (path / "vulkan/vk_icd.h").is_file()), None)
    if not include:
        pytest.skip("Needs the Vulkan headers from tools/windows/venus-build.sh")
    cc = ["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter", f"-I{include}"]
    library = [*cc, "-fPIC", "-shared", "-fvisibility=hidden"]
    test = ROOT / "tests/present_test.c"
    driver = tmp_path / "libvirtax_present.so"
    subprocess.run([*library, "-DMESA", test, "-o", tmp_path / "libvulkan_virtio.so"], check=True)
    subprocess.run([*library, ROOT / "tools/windows/present.c", "-o", driver], check=True)
    subprocess.run([*cc, "-rdynamic", test, driver, "-o", tmp_path / "test"], check=True)
    env = {**os.environ, "LD_LIBRARY_PATH": str(tmp_path)}
    env.pop("VIRTAX_REFRESH_HZ", None)
    subprocess.run([tmp_path / "test"], env=env, check=True, timeout=30)
