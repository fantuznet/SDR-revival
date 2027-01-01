#!/usr/bin/env bash
# Fake SDR tool for tests/smoke/run.sh. Linked into a temp bin dir under each
# tool's name (lsusb, rtl_test, hackrf_transfer, ...). Logs every call to
# $SMOKE_CALLS and answers according to $SMOKE_SCENARIO (pass | fail).
# Writing capture files: random bytes for "pass", zeros or short files for "fail".
set -u
tool=$(basename "$0")
printf '%s %s\n' "$tool" "$*" >> "${SMOKE_CALLS:?}"
scenario=${SMOKE_SCENARIO:-pass}
# A radio tool that never returns (SMOKE_HANG=<tool>): the callers' timeouts.
[[ $tool == "${SMOKE_HANG:-}" ]] && exec sleep 30

# Value following a flag: argval -n "$@"
argval() { local f=$1; shift; while [[ $# -gt 0 ]]; do [[ $1 == "$f" ]] && { echo "${2:-}"; return; }; shift; done; }
fill() { # fill <file> <bytes>: random for pass, zeros for flat
  if [[ $scenario != fail ]]; then head -c "$2" /dev/urandom > "$1"; else head -c "$2" /dev/zero > "$1"; fi
}

case "$tool" in
  lsusb)
    id=$(argval -d "$@")
    case "$scenario:$id" in
      *:1fc9:000c) exit 1 ;;                                  # never in DFU
      pass:0bda:2838) echo "Bus 001 Device 004: ID 0bda:2838 Realtek RTL2838UHIDIR" ;;
      pass:1d50:60a1|two-airspys:1d50:60a1) echo "Bus 003 Device 002: ID 1d50:60a1 OpenMoko Airspy" ;;
      hf-plus:03eb:800c) echo "Bus 003 Device 003: ID 03eb:800c Atmel Corp. Airspy HF+" ;;
      pass:1d50:6089) echo "Bus 001 Device 005: ID 1d50:6089 Great Scott Gadgets HackRF One" ;;
      micro:2cf0:5250|mixed:2cf0:5250) echo "Bus 004 Device 003: ID 2cf0:5250 Nuand bladeRF 2.0 micro" ;;
      legacy:1d50:6066) echo "Bus 003 Device 002: ID 1d50:6066 Nuand bladeRF" ;;
      duplicate:2cf0:5246)
        echo "Bus 004 Device 002: ID 2cf0:5246 Nuand LLC bladeRF"
        echo "Bus 004 Device 003: ID 2cf0:5246 Nuand LLC bladeRF" ;;
      zero:2cf0:5246|pass:2cf0:5246|mixed:2cf0:5246|j62-*:2cf0:5246) echo "Bus 004 Device 002: ID 2cf0:5246 Nuand LLC bladeRF" ;;
      fail:0bda:2838|rtl-*:0bda:2838) echo "Bus 001 Device 004: ID 0bda:2838 Realtek RTL2838UHIDIR" ;;
      fail:2cf0:5246) echo "Bus 004 Device 002: ID 2cf0:5246 Nuand LLC bladeRF" ;;
      *) exit 1 ;;                                            # fail: Airspy and HackRF missing
    esac ;;
  rtl_test)
    if [[ " $* " == *" -t "* && " $* " != *" -d "* ]]; then
      echo "Found 2 device(s):"
      echo "  0:  RTLSDRBlog, Blog V3, SN: 00000001"
      echo "  1:  Nooelec, NESDR SMArt v5, SN: 00000002"
    else
      echo "Found Rafael Micro R820T tuner"
      if [[ " $* " == *" -s "* ]]; then  # a stream, until the time is up
        echo "Reading samples in async mode..."
        [[ $scenario == rtl-start* ]] && echo "lost at least 40 bytes"
        [[ $scenario == rtl-start-twice ]] && echo "lost at least 64 bytes"
        [[ $scenario == rtl-late ]] && { sleep 1.5; echo "lost at least 512 bytes"; }
        sleep 3
      fi
    fi ;;
  rtl_sdr)
    n=$(argval -n "$@"); out="${!#}"
    if [[ $scenario == pass ]]; then fill "$out" $((n * 2)); echo "Reading samples in sync mode..."
    else fill "$out" $((n / 2)); echo "Short read, samples lost, exiting!"; fi ;;
  airspy_info)
    echo "Board ID Number: 0 (AIRSPY)"
    echo "Firmware Version: AirSpy NOS v1.0.0-rc10-6-g4008185 2020-05-08"
    if [[ $scenario == two-airspys ]]; then
      echo "Serial Number: 0xA74068C82F531693"
      echo "Board ID Number: 0 (AIRSPY)"
      echo "Firmware Version: AirSpy NOS v1.0.0-rc10-6-g4008185 2020-05-08"
      echo "Serial Number: 0xB7F3B2C9A1D0E8F6"
    fi ;;
  airspyhf_info)
    echo "AirSpy HF library version: 1.6.8"
    echo "S/N: 0xA74068C82F531693"
    echo "Part ID: 0x00000002"
    echo "Firmware Version: R6.0.1-CD" ;;
  airspyhf_rx) ;;
  airspy_rx)
    n=$(argval -n "$@"); fill "$(argval -r "$@")" $((n * 4)) ;;
  hackrf_info)
    if [[ $scenario == pass ]]; then
      echo "Found HackRF"; echo "Firmware Version: 2024.02.1 (API:1.08)"; echo "Hardware Revision: r9"
    else echo "No HackRF boards found."; exit 1; fi ;;
  hackrf_transfer)
    n=$(argval -n "$@"); fill "$(argval -r "$@")" $((n * 2)); echo "19.1 MiB / 1.000 sec = 19.1 MiB/second" ;;
  bladeRF-cli)
    script="$*"
    if [[ "$script" == *"rx config"* ]]; then
      file=$(sed -n 's/.*file=\([^ ;]*\).*/\1/p' <<<"$script"); n=$(sed -n 's/.* n=\([0-9]*\).*/\1/p' <<<"$script")
      fill "$file" $((n * 4))
    elif [[ "$script" == *"print smb_mode"* ]]; then
      case "$scenario" in
        j62-error) exit 1 ;;
        j62-missing) echo "SMB Output: 10 MHz" ;;
        j62-conflict) printf 'SMB Mode: Disabled\nSMB Mode: Input\n' ;;
        j62-*) echo "  SMB Mode: ${scenario#j62-}" ;;
        *) echo "  SMB Mode: Disabled" ;;
      esac
    else
      if [[ $scenario == zero ]]; then echo "  Serial #: 0000000000000000"
      else echo "  Serial #: 0123456789abcdef"; fi
      echo "  Firmware version: 2.4.0"; echo "  FPGA version: 0.15.3"
      if [[ $scenario == micro ]]; then echo "  FPGA size: 49 KLE"
      elif [[ $scenario == legacy ]]; then echo "  FPGA size: 40 KLE"
      else echo "  FPGA size: 115 KLE"; fi
      echo "  USB speed: SuperSpeed"
    fi ;;
  SoapySDRUtil)
    [[ "${1:-}" == --find=driver=* ]] || exit 1
    echo "Found device 0"; echo "  driver = ${1#--find=driver=}" ;;
  sdrbox)
    case "${1:-}" in
      devices) printf 'DRIVER  SERIAL    LABEL\nrtlsdr  00000001  Blog V3\n' ;;
      check) if [[ $scenario == pass ]]; then echo "/etc/sdrbox/stations.yaml: 5 devices, 4 stations, OK"
             else echo "error: /etc/sdrbox/stations.yaml not found"; exit 2; fi ;;
    esac ;;
  *) echo "stub: unknown tool $tool" >&2; exit 127 ;;
esac
exit 0
