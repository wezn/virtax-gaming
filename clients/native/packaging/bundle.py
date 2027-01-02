"""Build the Windows installer or the macOS disk image on that system.

First run libraries.sh PREFIX and make -C clients/native. Then run
python -m clients.native.packaging.bundle --prefix PREFIX --out FOLDER
with Python 3.13 for the processor that the app is for. Nothing is published, and
no developer certificate is used.
"""

import argparse
import plistlib
import py_compile
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
from pathlib import Path

from .fetch import fetch
from .payload import ROOT, VERSION, collect, vendor

HERE = Path(__file__).parent
NAME = "Virtax Gaming"
APP = "io.github.wezn.VirtaxGaming"
WINDOWS = sys.platform == "win32"
MACHINE = {"AMD64": "amd64", "arm64": "arm64", "x86_64": "x86_64"}
# Parts of Python that the app never imports.
UNUSED = (
    *("test", "idlelib", "tkinter", "turtledemo", "ensurepip", "pydoc_data", "lib2to3", "venv"),
    *("site-packages", "config-*", "turtle.py"),
)


def machine():
    import platform

    return MACHINE[platform.machine()]


def run(*command, **options):
    print("+", *(str(c) for c in command), flush=True)
    subprocess.run([str(c) for c in command], check=True, **options)


def python(destination, headers, cache):
    """The pinned build of Python, without its tests, GUI toolkit, headers and installer."""
    archive = fetch(f"python-{sys.platform}-{machine()}", cache)
    with tempfile.TemporaryDirectory() as folder:
        with tarfile.open(archive) as tar:
            tar.extractall(folder, filter="data")
        source = Path(folder, "python")
        library = source / ("Lib" if WINDOWS else "lib/python3.13")
        for pattern in UNUSED:
            for path in library.glob(pattern):
                shutil.rmtree(path) if path.is_dir() else path.unlink()
        if WINDOWS:
            for path in (*source.glob("DLLs/t*86t.dll"), *source.glob("DLLs/_t*.pyd")):
                path.unlink()
            keep = [library, source / "DLLs", *source.glob("*.dll"), *source.glob("LICENSE*")]
        else:
            for path in library.glob("lib-dynload/_t*.so"):
                path.unlink()
            keep = [library, *source.glob("lib/libpython3.13.dylib")]
        shutil.copytree(source / ("include" if WINDOWS else "include/python3.13"), headers)
        for path in keep:
            target = destination / path.relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            (shutil.copytree if path.is_dir() else shutil.copy2)(path, target)


def libraries(destination, prefix):
    """The player's library, what it was linked with and their licenses."""
    destination.mkdir(parents=True)
    built = ROOT / "clients/native/.build"
    if WINDOWS:
        shutil.copy2(built / "media.dll", destination)
        folders = [prefix / "bin", Path(shutil.which("gcc")).parent]
        waiting = ["media.dll"]
        while waiting:
            # Follow the import tables. Names that are in neither folder belong to Windows.
            table = subprocess.check_output(["objdump", "-p", str(destination / waiting.pop())], text=True)
            for name in re.findall(r"DLL Name: (\S+)", table):
                found = next((f / name for f in folders if (f / name).is_file()), None)
                if found and not (destination / name).exists():
                    shutil.copy2(found, destination)
                    waiting.append(name)
        return
    shutil.copy2(built / "media.dylib", destination)
    waiting = ["media.dylib"]
    while waiting:
        table = subprocess.check_output(["otool", "-L", str(destination / waiting.pop())], text=True)
        for name in re.findall(r"@rpath/(\S+)", table):
            if not (destination / name).exists():
                shutil.copy2((prefix / "lib" / name).resolve(), destination / name)
                waiting.append(name)
    for path in destination.iterdir():
        # Look beside the library itself, and nowhere else.
        commands = subprocess.check_output(["otool", "-l", str(path)], text=True)
        current = re.findall(r"cmd LC_RPATH\n.*\n\s+path (\S+)", commands)
        for old in current:
            run("install_name_tool", "-delete_rpath", old, path)
        run("install_name_tool", "-add_rpath", "@loader_path", path)


def stage(tree, headers, prefix, cache):
    """Everything except the launcher, with the same layout as the Linux package."""
    collect(tree)
    versions = vendor(tree / "vendor", cache / "wheels")
    shutil.copyfile(HERE / "run.py", tree / "run.py")
    python(tree / "python", headers, cache)
    libraries(tree / "clients/native/.build", prefix)
    shutil.copytree(prefix / "licenses", tree / "licenses")
    if not WINDOWS:
        with zipfile.ZipFile(fetch("certificates", cache)) as wheel:
            (tree / "certificates.pem").write_bytes(wheel.read("certifi/cacert.pem"))
            license = next(n for n in wheel.namelist() if n.endswith("LICENSE"))
            (tree / "licenses/certifi").mkdir()
            (tree / "licenses/certifi/LICENSE").write_bytes(wheel.read(license))
    for path in sorted(tree.rglob("*.py")):
        mode = py_compile.PycInvalidationMode.UNCHECKED_HASH
        py_compile.compile(path, dfile=str(path.relative_to(tree)), doraise=True, invalidation_mode=mode)
    parts = "".join(f"{name} {version}\n" for name, version in versions.items())
    (tree / "licenses/PYTHON-PACKAGES.txt").write_text(
        "Each package in the vendor folder keeps its license in its .dist-info folder.\n\n" + parts
    )


def picture(size):
    sys.path.insert(0, str(ROOT))
    from clients.native.desktop.ui import icon

    return icon(size)


def windows(work, out, prefix, cache):
    tree = work / NAME
    headers = work / "headers"
    stage(tree, headers, prefix, cache)
    picture(256).save(work / "app.ico", sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])
    numbers = ",".join([*VERSION.split("."), "0"])
    (work / "app.rc").write_text(
        f'1 ICON "app.ico"\n1 VERSIONINFO\nFILEVERSION {numbers}\nPRODUCTVERSION {numbers}\nBEGIN\n'
        'BLOCK "StringFileInfo"\nBEGIN\nBLOCK "040904b0"\nBEGIN\n'
        f'VALUE "FileDescription", "{NAME}"\nVALUE "ProductName", "{NAME}"\n'
        f'VALUE "FileVersion", "{VERSION}"\nVALUE "ProductVersion", "{VERSION}"\n'
        'END\nEND\nBLOCK "VarFileInfo"\nBEGIN\nVALUE "Translation", 0x409, 1200\nEND\nEND\n'
    )
    run("windres", "app.rc", "app.o", cwd=work)
    launcher = HERE / "launcher.c"
    flags = ["-O2", "-Wall", "-Wextra", "-municode", "-mwindows", "-static", "-s", f"-I{headers}"]
    run("gcc", *flags, launcher, work / "app.o", "-o", tree / f"{NAME}.exe")
    shutil.make_archive(str(out / f"virtax-gaming-{VERSION}-windows-x64"), "zip", work, NAME)
    target = out / f"virtax-gaming-{VERSION}-windows-x64-setup.exe"
    script = HERE / "windows/installer.nsi"
    values = {"VERSION": VERSION, "TREE": tree, "OUTPUT": target, "ICON": work / "app.ico"}
    run("makensis", "-V2", *(f"-D{k}={v}" for k, v in values.items()), script)


def macos(work, out, prefix, cache):
    app = work / f"{NAME}.app"
    resources = app / "Contents/Resources"
    headers = work / "headers"
    stage(resources, headers, prefix, cache)
    (app / "Contents/MacOS").mkdir()
    picture(1024).save(resources / "app.icns")
    with (app / "Contents/Info.plist").open("wb") as file:
        plistlib.dump(
            {
                "CFBundleIdentifier": APP,
                "CFBundleName": NAME,
                "CFBundleDisplayName": NAME,
                "CFBundleExecutable": NAME,
                "CFBundleIconFile": "app.icns",
                "CFBundlePackageType": "APPL",
                "CFBundleShortVersionString": VERSION,
                "CFBundleVersion": VERSION,
                "LSApplicationCategoryType": "public.app-category.games",
                "LSMinimumSystemVersion": "12.0",
                "NSHighResolutionCapable": True,
            },
            file,
        )
    flags = ["-O2", "-Wall", "-Wextra", "-mmacosx-version-min=12.0", f"-I{headers}"]
    run("cc", *flags, HERE / "launcher.c", "-o", app / "Contents/MacOS" / NAME)
    # Apple silicon only runs signed code. This signature names no developer, so macOS
    # still warns about the download. Sign the parts first, then the whole app.
    for path in sorted(p for p in resources.rglob("*") if p.suffix in (".so", ".dylib")):
        run("codesign", "--force", "--sign", "-", path)
    run("codesign", "--force", "--sign", "-", app)
    run("codesign", "--verify", "--deep", "--strict", app)
    (work / "disk").mkdir()
    shutil.move(app, work / "disk")
    (work / "disk/Applications").symlink_to("/Applications")
    image = out / f"virtax-gaming-{VERSION}-macos-{machine()}.dmg"
    create = "hdiutil", "create", "-volname", NAME, "-srcfolder", work / "disk", "-format", "UDZO", image
    for attempt in range(4):
        image.unlink(missing_ok=True)
        try:
            run(*create)
            break
        except subprocess.CalledProcessError:
            # macOS sometimes says "Resource busy" while it still scans the new files.
            if attempt == 3:
                raise
            time.sleep(5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, required=True, help="The folder given to libraries.sh")
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    parser.add_argument("--cache", type=Path, default=ROOT / ".build/desktop-downloads")
    args = parser.parse_args()
    if sys.version_info[:2] != (3, 13):
        parser.error("Use Python 3.13, the version that the app includes")
    args.out.mkdir(parents=True, exist_ok=True)
    args.cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as folder:
        build = windows if WINDOWS else macos
        build(Path(folder).resolve(), args.out.resolve(), args.prefix.resolve(), args.cache.resolve())


if __name__ == "__main__":
    main()
