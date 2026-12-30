// Ordinary SDL2 application. Run with the arrow keys, with or without PTM.
#include <SDL2/SDL.h>

int main(void) {
    if (SDL_Init(SDL_INIT_VIDEO))
        return 1;
    SDL_Window *window = SDL_CreateWindow("SDL probe", 0, 0, 640, 360, 0);
    if (!window)
        return 1;
    SDL_Surface *screen = SDL_GetWindowSurface(window);
    if (!screen)
        return 1;
    SDL_Rect square = {308, 168, 24, 24};
    SDL_Event event;
    do {
        SDL_FillRect(screen, NULL, SDL_MapRGB(screen->format, 16, 32, 48));
        SDL_FillRect(screen, &square, SDL_MapRGB(screen->format, 240, 192, 64));
        SDL_UpdateWindowSurface(window);
        if (!SDL_WaitEvent(&event))
            return 1;
        if (event.type == SDL_KEYDOWN && !event.key.repeat) {
            SDL_Keycode key = event.key.keysym.sym;
            square.x += 32 * ((key == SDLK_RIGHT) - (key == SDLK_LEFT));
            square.y += 32 * ((key == SDLK_DOWN) - (key == SDLK_UP));
        }
    } while (event.type != SDL_QUIT);
    SDL_Quit();
    return 0;
}
