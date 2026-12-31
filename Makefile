SHELL := /bin/bash
CC ?= cc
CFLAGS ?= -O2 -g
WARN := -std=gnu11 -Wall -Wextra -Werror -ffile-prefix-map="$(CURDIR)"=.
LIBS := -l:libEGL.so.1 -l:libOpenGL.so.0 -l:libgbm.so.1 -lz -ldl
PYTHON ?= .venv/bin/python
G := .build/game
S := .build/startrail
STARTRAIL_GAME ?= examples/startrail/game.c

.PHONY: all game check-local setup check test browser lint clean package package-offline test-release
all: game
check-local: .build/check-local
	EGL_LOG_LEVEL=fatal $<
.build/check-local: tools/check_local.c game/platform.c game/platform.h Makefile
	mkdir -p .build
	$(CC) $(CFLAGS) $(WARN) -Igame tools/check_local.c game/platform.c $(LIBS) -o $@
game: $(G)/quay $(G)/quay.atlas $(G)/gate.so $(G)/quay.frag $(G)/tide.frag $(S)/game $(S)/board.frag $(S)/moment.json
setup:
	UV_PROJECT_ENVIRONMENT=.venv uv sync --frozen
	$(MAKE) game
check: setup
	uv lock --check
	$(MAKE) lint
	$(MAKE) test
$(G) $(S):
	mkdir -p $@
$(S)/game: sdk/runner.c sdk/moment.h game/platform.c game/platform.h $(STARTRAIL_GAME) Makefile | $(S)
	$(CC) $(CFLAGS) $(WARN) -Igame -Isdk sdk/runner.c game/platform.c $(STARTRAIL_GAME) $(LIBS) -o $@
$(S)/%: examples/startrail/% | $(S)
	cp $< $@
$(G)/quay: game/main.c game/platform.c game/platform.h Makefile | $(G)
	$(CC) $(CFLAGS) $(WARN) game/main.c game/platform.c $(LIBS) -o $@
$(G)/gate.so: game/gate.c Makefile | $(G)
	$(CC) $(CFLAGS) $(WARN) -fPIC -shared $< -o $@
$(G)/quay.atlas: game/art.py | $(G)
	$(PYTHON) $< $@
$(G)/%.frag: game/%.frag | $(G)
	cp $< $@
test: game
	$(PYTHON) -m pytest
package: game
	$(PYTHON) -m tools.package
package-offline: game
	$(PYTHON) -m tools.package --with-wheels
test-release: game
	$(PYTHON) -m tools.release_test
browser: game
	$(PYTHON) -m tools.motion_test
	$(PYTHON) -m tools.practice_test
	$(PYTHON) -m tools.walkthrough --preview --out .build/browser-preview
	$(PYTHON) -m tools.kit_walkthrough --preview --out .build/kit-preview
	$(PYTHON) -m tools.recovery_test
	$(PYTHON) -m tools.capacity
	$(PYTHON) -m tools.access_test
	$(PYTHON) -m tools.turns_test
	$(PYTHON) -m tools.operations_test
	$(PYTHON) -m tools.delivery_test
	$(PYTHON) -m tools.compatibility
	$(PYTHON) -m tools.results_test --out .build/results-neon
	$(PYTHON) -m tools.results_test --kit --out .build/results-startrail
	$(PYTHON) -m tools.collection_test
	$(PYTHON) -m tools.backup_test --out .build/backup-preview
	$(PYTHON) -m tools.relay_test --out .build/relay-preview
	$(PYTHON) -m tools.games_test
	$(PYTHON) -m tools.starter_test
	$(PYTHON) -m tools.lobby_test
	$(PYTHON) -m tools.load_test
	$(PYTHON) -m tools.soak --rounds 3 --stream
lint:
	.venv/bin/ruff check serve tools tests game deploy examples/bankshot sdk/web.py
	.venv/bin/ruff format --check serve tools tests game deploy examples/bankshot sdk/web.py
	.venv/bin/clang-format --dry-run --Werror game/*.[ch] examples/*/game.c sdk/*.[ch] tools/check_local.c tools/window_fixtures/*.c tools/windows/fixtures/*.[ch]
	sh -n ptm
clean:
	rm -rf $(G) $(S) .build/check-local
