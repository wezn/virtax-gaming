SHELL := /bin/bash
CC ?= cc
CFLAGS ?= -O2 -g
WARN := -std=gnu11 -Wall -Wextra -Werror
LIBS := -l:libEGL.so.1 -l:libOpenGL.so.0 -l:libgbm.so.1 -ldl
PYTHON ?= .venv/bin/python
G := .build/game
S := .build/startrail

.PHONY: all game setup test clean
all: game
game: $(G)/quay $(G)/quay.atlas $(G)/gate.so $(G)/quay.frag $(G)/tide.frag $(S)/game $(S)/board.frag $(S)/moment.json
setup:
	uv sync --frozen
	$(MAKE) game
$(G) $(S):
	mkdir -p $@
$(S)/game: sdk/runner.c sdk/moment.h game/platform.c game/platform.h examples/startrail/game.c | $(S)
	$(CC) $(CFLAGS) $(WARN) -Igame -Isdk sdk/runner.c game/platform.c examples/startrail/game.c $(LIBS) -o $@
$(S)/%: examples/startrail/% | $(S)
	cp $< $@
$(G)/quay: game/main.c game/platform.c game/platform.h | $(G)
	$(CC) $(CFLAGS) $(WARN) game/main.c game/platform.c $(LIBS) -o $@
$(G)/gate.so: game/gate.c | $(G)
	$(CC) $(CFLAGS) $(WARN) -fPIC -shared $< -o $@
$(G)/quay.atlas: game/art.py | $(G)
	$(PYTHON) $< $@
$(G)/%.frag: game/%.frag | $(G)
	cp $< $@
test: game
	$(PYTHON) -m pytest
clean:
	rm -rf $(G) $(S)
