# libsdrdsp-vk.so: Vulkan compute kernels for sdrdsp (see docs/gpu.md).
#
#   make            build build/libsdrdsp-vk.so (needs libvulkan-dev, glslang-tools)
#   make test       build it and run the C self-test on the first Vulkan device
#   make install DESTDIR=... LIBDIR=/usr/lib/sdrdsp
#
# The SPIR-V kernels are compiled at build time and embedded in the library,
# so the installed package needs only the Vulkan loader (libvulkan1) and a
# driver. Debian 13, Ubuntu 26.04 and Raspberry Pi OS ship both tools.
CC ?= cc
GLSLANG ?= glslangValidator
CFLAGS ?= -O2 -g
override CFLAGS += -std=gnu11 -fPIC -Wall -Wextra -Wno-missing-field-initializers -Werror=implicit-function-declaration -fvisibility=default
override LDLIBS += -lvulkan -lm
LIBDIR ?= /usr/lib/sdrdsp
BUILD ?= build
KERNELS := load fft gather power

all: $(BUILD)/libsdrdsp-vk.so

$(BUILD):
	mkdir -p $@

$(BUILD)/%.h: shaders/%.comp shaders/common.glsl | $(BUILD)
	$(GLSLANG) -V --target-env vulkan1.0 --vn spv_$* -o $@ $<

$(BUILD)/shaders.h: $(KERNELS:%=$(BUILD)/%.h)
	{ echo '#include <stdint.h>'; for f in $^; do sed -e 's/^const uint32_t/static const uint32_t/' -e '/pragma once/d' $$f; done; } > $@

$(BUILD)/libsdrdsp-vk.so: sdrvk.c $(BUILD)/shaders.h
	$(CC) $(CPPFLAGS) $(CFLAGS) -I$(BUILD) -shared -Wl,-soname,libsdrdsp-vk.so $(LDFLAGS) -o $@ $< $(LDLIBS)

$(BUILD)/selftest: selftest.c $(BUILD)/libsdrdsp-vk.so
	$(CC) $(CPPFLAGS) $(CFLAGS) $(LDFLAGS) -o $@ $< -L$(BUILD) -Wl,-rpath,'$$ORIGIN' -lsdrdsp-vk -lm

test: $(BUILD)/selftest
	$(BUILD)/selftest

install: $(BUILD)/libsdrdsp-vk.so
	install -D -m 0644 $< $(DESTDIR)$(LIBDIR)/libsdrdsp-vk.so

clean:
	rm -rf $(BUILD)

.PHONY: all test install clean
