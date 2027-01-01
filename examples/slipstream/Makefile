ROOT := ../..
OUT := $(ROOT)/.build/slipstream
VIRTAX ?= $(ROOT)/../virtax-gpu
.PHONY: all gamecast
all:
	mkdir -p $(OUT)
	$(CC) -O3 -Wall -Wextra -Werror -I$(ROOT)/game flight.c $(ROOT)/game/platform.c -o $(OUT)/game -l:libEGL.so.1 -l:libOpenGL.so.0 -l:libgbm.so.1 -lz -lm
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
