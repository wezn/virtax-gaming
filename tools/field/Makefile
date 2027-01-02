# From the repository root in a separate test checkout.
PKGS := libavcodec libavutil libswscale sdl2 opus
AUX := clients/native/present.c clients/native/surface.c
ifeq ($(shell uname -s),Darwin)
  LIB := clients/native/.build/media.dylib
  SHARED := -dynamiclib -framework CoreVideo -framework IOSurface -framework OpenGL -DGL_SILENCE_DEPRECATION
else
  LIB := clients/native/.build/media.so
  SHARED := -shared -Wl,-z,defs
endif
.PHONY: probe
probe:
	pkg-config --atleast-version=2.0.18 sdl2
	pkg-config --exists $(PKGS)
	mkdir -p $(dir $(LIB))
	$(CC) -std=c11 -O2 -Wall -Wextra -fPIC $(CPPFLAGS) $(CFLAGS) $(SHARED) $(LDFLAGS) \
	    $$(pkg-config --cflags $(PKGS)) tools/field/probe.c $(AUX) $$(pkg-config --libs $(PKGS)) -lm -o $(LIB).new
	mv $(LIB).new $(LIB)
