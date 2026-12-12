# GNU Radio flowgraphs for the SDR box.
#   make -C gnuradio grc        open GNU Radio Companion with the sdrdsp package on the path
#   make -C gnuradio compile    turn every .grc into a runnable Python script in build/
#   make -C gnuradio check      compile + run the offline test suite (no radios needed)
ROOT   := $(abspath $(dir $(lastword $(MAKEFILE_LIST)))/..)
PY     ?= python3
GRCC   ?= $(shell command -v grcc)
export PYTHONPATH := $(ROOT)$(if $(PYTHONPATH),:$(PYTHONPATH))

FLOWGRAPHS := $(wildcard flowgraphs/*.grc)
SCRIPTS    := $(patsubst flowgraphs/%.grc,build/%.py,$(FLOWGRAPHS))

.PHONY: grc compile check clean
grc:
	gnuradio-companion $(FLOWGRAPHS) &

compile: $(SCRIPTS)
build/%.py: flowgraphs/%.grc
	@mkdir -p build
	$(PY) $(GRCC) -o build $<

check: compile
	cd $(ROOT) && $(PY) -m pytest -q tests

clean:
	rm -rf build
