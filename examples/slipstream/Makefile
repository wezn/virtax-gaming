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
