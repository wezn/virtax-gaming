CC ?= cc
CFLAGS ?= -O2
PTM ?= ptm
FLAGS := -std=gnu11 -Wall -Wextra -Werror -Iruntime
LIBS := -l:libEGL.so.1 -l:libOpenGL.so.0 -l:libgbm.so.1 -lz -ldl
ASSETS := moment.json board.frag

.PHONY: all check clean
all: build/game $(addprefix build/,$(ASSETS))

build:
	mkdir -p build

build/game: game.c runtime/runner.c runtime/platform.c $(wildcard runtime/*.h) Makefile | build
	$(CC) $(CFLAGS) $(FLAGS) runtime/runner.c runtime/platform.c game.c $(LIBS) -o $@

build/%: % | build
	cp $< $@

# This exercises the runtime, all buttons and an independent regression test in software.
check: all
	"$(PTM)" certify build --preview --moves 1
	"$(PTM)" suite tests --preview --game build --junit build/tests.xml

clean:
	rm -rf build
