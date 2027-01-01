/* Start the bundled Python inside this process, so that the system sees one signed
 * app with its own name and icon. It holds no logic of its own. */
#ifdef _WIN32
#include <windows.h>
#endif
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <stdio.h>
#include <stdlib.h>
#include <wchar.h>

#ifdef _WIN32
#define SEPARATOR L'\\'
#define LIBRARY L"python\\python313.dll"
#define HOME L"python"
#define SCRIPT L"run.py"
#define SYMBOL(name) ((__typeof__(&name))(void (*)(void))GetProcAddress(library, #name))
#else
#include <dlfcn.h>
#include <limits.h>
#include <locale.h>
#include <mach-o/dyld.h>
#include <string.h>
#define SEPARATOR L'/'
#define HOME L"../Resources/python"
#define SCRIPT L"../Resources/run.py"
#define SYMBOL(name) ((__typeof__(&name))dlsym(library, #name))
#endif

static int start(
#ifdef _WIN32
    HMODULE library, int argc, wchar_t **argv,
#else
    void *library, int argc, char **argv,
#endif
    const wchar_t *home, const wchar_t *script) {
    PyConfig config;
    PyStatus status;
    SYMBOL(PyConfig_InitIsolatedConfig)(&config);
    // The installed files never change, which also keeps a macOS signature valid.
    config.write_bytecode = 0;
    config.parse_argv = 0;
    status = SYMBOL(PyConfig_SetString)(&config, &config.home, home);
    if (!SYMBOL(PyStatus_Exception)(status))
        status = SYMBOL(PyConfig_SetString)(&config, &config.run_filename, script);
    if (!SYMBOL(PyStatus_Exception)(status))
#ifdef _WIN32
        status = SYMBOL(PyConfig_SetArgv)(&config, argc, argv);
#else
        status = SYMBOL(PyConfig_SetBytesArgv)(&config, argc, argv);
#endif
    if (!SYMBOL(PyStatus_Exception)(status))
        status = SYMBOL(Py_InitializeFromConfig)(&config);
    SYMBOL(PyConfig_Clear)(&config);
    if (SYMBOL(PyStatus_Exception)(status))
        return 1;
    return SYMBOL(Py_RunMain)();
}

#ifdef _WIN32
int WINAPI wWinMain(HINSTANCE instance, HINSTANCE before, PWSTR line, int show) {
    (void)instance, (void)before, (void)line, (void)show;
    wchar_t folder[MAX_PATH], path[3][MAX_PATH + 32];
    DWORD length = GetModuleFileNameW(NULL, folder, MAX_PATH);
    if (!length || length == MAX_PATH)
        return 1;
    *(wcsrchr(folder, SEPARATOR) + 1) = 0;
    const wchar_t *names[] = {LIBRARY, HOME, SCRIPT};
    for (int i = 0; i < 3; i++)
        swprintf(path[i], MAX_PATH + 32, L"%ls%ls", folder, names[i]);
    HMODULE library =
        LoadLibraryExW(path[0], NULL, LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_SYSTEM32);
    if (!library) {
        MessageBoxW(NULL, L"Some files are missing. Install Virtax Gaming again.", L"Virtax Gaming",
                    MB_ICONERROR);
        return 1;
    }
    return start(library, __argc, __wargv, path[1], path[2]);
}
#else
int main(int argc, char **argv) {
    char place[4096], real[PATH_MAX], file[PATH_MAX + 64];
    uint32_t size = sizeof(place);
    if (_NSGetExecutablePath(place, &size) || !realpath(place, real))
        return 1;
    *strrchr(real, '/') = 0;
    snprintf(file, sizeof(file), "%s/../Resources/python/lib/libpython3.13.dylib", real);
    void *library = dlopen(file, RTLD_NOW | RTLD_GLOBAL);
    if (!library) {
        fprintf(stderr, "Some files are missing. Install Virtax Gaming again.\n");
        return 1;
    }
    // Paths are UTF-8 here, whatever the locale says.
    setlocale(LC_CTYPE, "UTF-8");
    wchar_t folder[PATH_MAX], home[PATH_MAX + 64], script[PATH_MAX + 64];
    if (mbstowcs(folder, real, PATH_MAX) >= PATH_MAX)
        return 1;
    swprintf(home, PATH_MAX + 64, L"%ls/%ls", folder, HOME);
    swprintf(script, PATH_MAX + 64, L"%ls/%ls", folder, SCRIPT);
    return start(library, argc, argv, home, script);
}
#endif
