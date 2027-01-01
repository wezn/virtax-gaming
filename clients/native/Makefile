# Optional desktop dependencies stay out of the server and its release.
CC ?= cc
CFLAGS ?= -O2 -g
ROOT := ../..
PKGS := libavcodec libavutil libswscale sdl2 opus
WARN := -std=c11 -Wall -Wextra -Werror -ffile-prefix-map="$(CURDIR)"=.
OUT := .build/media.so
DIRECT := .build/cuda-gl.so
CUDA_HOME ?= /usr/local/cuda

.PHONY: all test lint clean
all: $(OUT)
$(OUT): media.c Makefile
	pkg-config --atleast-version=2.0.18 sdl2
	pkg-config --print-errors --exists $(PKGS)
	mkdir -p .build
	$(CC) $(WARN) $(CFLAGS) $(CPPFLAGS) -shared -fPIC -Wl,-z,defs $(LDFLAGS) \
	    $$(pkg-config --cflags $(PKGS)) media.c $$(pkg-config --libs $(PKGS)) -o $@
# NVIDIA and OpenGL development files are needed only for this explicit target.
.PHONY: cuda-gl
cuda-gl: $(DIRECT)
$(DIRECT): media.c cuda_gl.c cuda_gl.h Makefile
	pkg-config --atleast-version=2.0.18 sdl2
	pkg-config --print-errors --exists $(PKGS) gl
	mkdir -p .build
	$(CC) $(WARN) $(CFLAGS) $(CPPFLAGS) -shared -fPIC -Wl,-z,defs $(LDFLAGS) \
	    -DVX_CUDA_GL -I"$(CUDA_HOME)/include" $$(pkg-config --cflags $(PKGS) gl) \
	    media.c cuda_gl.c $$(pkg-config --libs $(PKGS) gl) -lcuda -o $@
lint:
	$(ROOT)/.venv/bin/ruff check .
	$(ROOT)/.venv/bin/ruff format --check .
	$(ROOT)/.venv/bin/clang-format --dry-run --Werror *.[ch]
test: all
	cd $(ROOT) && .venv/bin/python -m pytest -q clients/native
clean:
	rm -f $(OUT) $(DIRECT)
