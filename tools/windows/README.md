# Windows graphics check on ARM64

This small Windows x64 program requests Direct3D feature level 11.0, creates a window and swap chain, clears the back buffer to red, green and blue, and verifies every pixel in staging memory before each presentation. It exits with a nonzero status on failure. The test does not need a game, an account or a network connection.

Build with Clang, LLD and the MinGW-w64 x64 headers and import libraries. From the repository root on Ubuntu 24.04, adjust `M` if using locally extracted packages.

```sh
M=/usr/x86_64-w64-mingw32
mkdir -p .build/d3d11
clang --target=x86_64-w64-windows-gnu -O2 -isystem "$M/include" -c tools/windows/d3d11.c -o .build/d3d11/check.obj
lld-link-18 /entry:start /subsystem:console /nodefaultlib .build/d3d11/check.obj \
  "$M/lib/libkernel32.a" "$M/lib/libuser32.a" "$M/lib/libd3d11.a" "$M/lib/libdxguid.a" \
  /out:.build/d3d11/check.exe
```

Use a private Wine prefix and a display with working Vulkan presentation. Point `WINE` to an x86-64 Wine binary, `BOX64` to the Box64 source tree, and `DXVK` to the unpacked DXVK release. Run this from a new test directory to keep DLLs separate from any game installation.

```sh
cd .build/d3d11
cp "$DXVK/x64/d3d11.dll" "$DXVK/x64/dxgi.dll" .
export BOX64_LD_LIBRARY_PATH="$BOX64/x64lib"
WINEDLLOVERRIDES='dxgi,d3d11=n' box64 "$WINE" check.exe
```

Check the DXVK logs for the selected device as well as the successful exit. The tested GB10 host used Ubuntu ARM64, Box64 v0.4.4, Wine 11.0 x86-64 WoW64, DXVK 3.2.1 and NVIDIA 580.173.02. All three 640 × 360 readbacks matched. This checks the host graphics path only. The current Virtax VirGL display exposes OpenGL, and the same DXVK path needs a Vulkan-capable guest. Passing this check does not establish compatibility with a specific game or its online services.

## Overwatch launcher trial

On the GB10, the official Battle.net installer ran in a dedicated Wine 11.0 WoW64 prefix on an isolated X display. The embedded browser repeatedly exited before login under stock Wine. A separate copy of the prefix with Wine **11.0 Staging**, Box64 v0.4.4 and browser hardware acceleration off reached the Battle.net login form. The launcher language was English (UK). The Windows test above also passed with DXVK 3.2.1 in that Staging prefix.

The test used the x64 DXVK libraries for the game and left the 32-bit launcher separate. No Blizzard software, Wine prefix, credentials or remote display links are included here. Reaching the login form is not proof that Overwatch can install, launch, join a match or run in a Virtax VM.
