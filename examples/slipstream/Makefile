ROOT := ../..
OUT := $(ROOT)/.build/slipstream
VIRTAX ?= $(ROOT)/../virtax-gpu
BUILD = $(CC) -O3 -Wall -Wextra -Werror -I$(ROOT)/game flight.c $(ROOT)/game/platform.c
LIBS = -l:libEGL.so.1 -l:libOpenGL.so.0 -l:libgbm.so.1 -lz -lm
.PHONY: all gamecast
# The library plays in 1080p. The standalone lab keeps its 720p monitor.
all:
	mkdir -p $(OUT)
	$(BUILD) -o $(OUT)/game $(LIBS)
	$(BUILD) -DSCREEN_WIDTH=1920 -DSCREEN_HEIGHT=1080 -o $(OUT)/game-1080 $(LIBS)
	cp flight.frag $(OUT)/

# Use a dedicated copy in the private library. Never replace an installed
# worker's monitor or change the standalone game's 60 Hz path.
gamecast: all
	$(MAKE) -C $(VIRTAX)/worker/gpu/virgl install DESTDIR="$(abspath $(OUT))/virgl"

# Optional. Stage only the private checkpoint helper for this checkout.
.PHONY: checkpoint-vmm
checkpoint-vmm:
	@set -eu; \
	bin="$(abspath $(VIRTAX))/target/release/virtax-vmm"; \
	"$$bin" --help | grep -q -- '--virgl-checkpoint-base ' || { echo 'Build the matching VMM first' >&2; exit 1; }; \
	dir="$(ROOT)/.build/slipstream-checkpoint"; mkdir -p "$$dir"; \
	tmp=$$(mktemp "$$dir/virtax-vmm.XXXXXXXX"); \
	trap 'rm -f "$$tmp"' EXIT; \
	install -m 700 "$$bin" "$$tmp"; \
	mv -T "$$tmp" "$$dir/virtax-vmm"
