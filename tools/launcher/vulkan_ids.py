"""Print the NVIDIA Vulkan driver's own identities as JSON.

This is a short child process, so the launcher never keeps a GPU client open.
"""

import ctypes
import json
import os
import subprocess
import sys

DRIVER = "/usr/share/vulkan/icd.d/nvidia_icd.json"
APPLICATION, INSTANCE, PROPERTIES, IDENTITIES = 0, 1, 1000059001, 1000071004
NVIDIA = 0x10DE


class Application(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("next", ctypes.c_void_p),
        ("name", ctypes.c_char_p),
        ("version", ctypes.c_uint32),
        ("engine", ctypes.c_char_p),
        ("engine_version", ctypes.c_uint32),
        ("api", ctypes.c_uint32),
    ]


class Instance(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("next", ctypes.c_void_p),
        ("flags", ctypes.c_uint32),
        ("application", ctypes.POINTER(Application)),
        ("layers", ctypes.c_uint32),
        ("layer_names", ctypes.c_void_p),
        ("extensions", ctypes.c_uint32),
        ("extension_names", ctypes.c_void_p),
    ]


class Identities(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("next", ctypes.c_void_p),
        ("device", ctypes.c_uint8 * 16),
        ("driver", ctypes.c_uint8 * 16),
        ("luid", ctypes.c_uint8 * 8),
        ("node", ctypes.c_uint32),
        ("valid", ctypes.c_uint32),
    ]


class Properties(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("next", ctypes.c_void_p),
        ("api", ctypes.c_uint32),
        ("driver", ctypes.c_uint32),
        ("vendor", ctypes.c_uint32),
        ("device", ctypes.c_uint32),
        ("kind", ctypes.c_uint32),
        ("name", ctypes.c_char * 256),
        ("pipeline_cache", ctypes.c_uint8 * 16),
        # The limits which follow are not needed. This is larger than they are.
        ("limits", ctypes.c_uint64 * 128),
    ]


def query():
    vulkan = ctypes.CDLL("libvulkan.so.1")
    handle = ctypes.c_void_p

    def call(name, *args):
        if getattr(vulkan, name)(*args):
            raise RuntimeError(f"{name} failed")

    instance = handle()
    app = Application(type=APPLICATION, api=1 << 22 | 1 << 12)
    call(
        "vkCreateInstance",
        ctypes.byref(Instance(type=INSTANCE, application=ctypes.pointer(app))),
        None,
        ctypes.byref(instance),
    )
    count = ctypes.c_uint32()
    call("vkEnumeratePhysicalDevices", instance, ctypes.byref(count), None)
    devices = (handle * count.value)()
    call("vkEnumeratePhysicalDevices", instance, ctypes.byref(count), devices)
    found = []
    read = vulkan.vkGetPhysicalDeviceProperties2
    read.argtypes, read.restype = [handle, handle], None
    for device in devices:
        ids = Identities(type=IDENTITIES)
        info = Properties(type=PROPERTIES, next=ctypes.addressof(ids))
        read(device, ctypes.byref(info))
        if info.vendor == NVIDIA:
            found.append(
                {
                    "pipelineCache": bytes(info.pipeline_cache).hex(),
                    "device": bytes(ids.device).hex(),
                    "driver": bytes(ids.driver).hex(),
                    "driverVersion": info.driver,
                }
            )
    if not found:
        raise RuntimeError("Expected an NVIDIA Vulkan device")
    return found


def identities():
    result = subprocess.run(
        [sys.executable, "-I", __file__],
        env={"PATH": os.defpath, "VK_DRIVER_FILES": DRIVER},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
        timeout=10,
    )
    return json.loads(result.stdout)


if __name__ == "__main__":
    print(json.dumps(query()))
