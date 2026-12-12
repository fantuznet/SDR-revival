<!-- markdownlint-disable-file MD041 -->
## What changed and why

<!-- The behaviour being fixed or added, and the issue it addresses. -->

## Targets

<!-- Debian 13 and Ubuntu 26.04 are both first class. Note anything that differs between them, or "None". -->

## Verification

<!-- Check only what you actually ran. If not run, explain why. -->

- [ ] `ruff check . && ruff format --check .`
- [ ] `shellcheck -x -S warning scripts/*.sh`
- [ ] `cd sdrbox && pytest` (controller, simulated devices)
- [ ] `make -C gnuradio check` (flowgraphs, needs GNU Radio)
- [ ] Tried on real hardware (say which radios)

## Radio safety

<!-- Anything that can transmit: which bands, which guard refuses outside them, and how it was tested without radiating. Write "Receive only" if nothing transmits. -->

## Remaining limitations

<!-- What this change does not cover yet. -->
