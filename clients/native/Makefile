# Optional desktop dependencies stay out of the server and its release.
CC ?= cc
CFLAGS ?= -O2 -g
ROOT := ../..
PKGS := libavcodec libavutil libswscale sdl2 opus
WARN := -std=c11 -Wall -Wextra -Werror -ffile-prefix-map="$(CURDIR)"=.
OUT := .build/media.so

.PHONY: all test lint screenshots clean
all: $(OUT)
$(OUT): media.c present.c sound.c media.h Makefile
	pkg-config --atleast-version=2.0.18 sdl2
	pkg-config --print-errors --exists $(PKGS)
	mkdir -p .build
	$(CC) $(WARN) $(CFLAGS) $(CPPFLAGS) -shared -fPIC -Wl,-z,defs $(LDFLAGS) \
	    $$(pkg-config --cflags $(PKGS)) media.c present.c sound.c $$(pkg-config --libs $(PKGS)) -lm -o $@
lint:
	$(ROOT)/.venv/bin/ruff check .
	$(ROOT)/.venv/bin/ruff format --check .
	$(ROOT)/.venv/bin/clang-format --dry-run --Werror *.[ch]
test: all
	cd $(ROOT) && .venv/bin/python -m pytest -q clients/native
screenshots: all
	cd $(ROOT) && VIRTAX_SCREENSHOTS=clients/native/images .venv/bin/python -m pytest -q clients/native/test_screenshots.py
clean:
	rm -f $(OUT)
