ROOT := ../..
OUT := $(ROOT)/.build/slipstream
all:
	mkdir -p $(OUT)
	$(CC) -O3 -Wall -Wextra -Werror -I$(ROOT)/game flight.c $(ROOT)/game/platform.c -o $(OUT)/game -l:libEGL.so.1 -l:libOpenGL.so.0 -l:libgbm.so.1 -lz -lm
	cp flight.frag $(OUT)/
