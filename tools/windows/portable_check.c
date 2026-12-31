// Entry point for the optional disposable Windows-game integration test.
// Require the selected asset and empty save directory, exclude a neighbour
// and reject any progress left behind by a builder or another session.
#include <windows.h>

void launch_game(void);
void start(void) {
    if (GetFileAttributesA("Assets\\example.txt") == INVALID_FILE_ATTRIBUTES)
        ExitProcess(22);
    if (GetFileAttributesA("excluded.txt") != INVALID_FILE_ATTRIBUTES)
        ExitProcess(23);
    HANDLE save = CreateFileA("Assets\\Saves\\local.sav", GENERIC_WRITE, 0, NULL, CREATE_NEW,
                              FILE_ATTRIBUTE_NORMAL, NULL);
    if (save == INVALID_HANDLE_VALUE)
        ExitProcess(24);
    CloseHandle(save);
    launch_game();
}
