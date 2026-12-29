SHELL := /bin/bash
CC ?= cc
CFLAGS ?= -O2 -g
WARN := -std=gnu11 -Wall -Wextra -Werror
LIBS := -l:libEGL.so.1 -l:libOpenGL.so.0 -l:libgbm.so.1 -ldl
PYTHON ?= .venv/bin/python
G := .build/game

.PHONY: all game setup test clean
all: game
game: $(G)/quay $(G)/quay.atlas $(G)/gate.so $(G)/quay.frag $(G)/tide.frag
setup:
	uv sync --frozen
	$(MAKE) game
$(G):
	mkdir -p $@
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
	rm -rf $(G)
