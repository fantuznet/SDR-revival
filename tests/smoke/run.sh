#!/usr/bin/env bash
# Tests for scripts/05-smoke-test.sh with stubbed SDR tools (no radios, no bats).
#
#   tests/smoke/run.sh
#
# Every SDR tool is replaced by tests/smoke/stub-tool.sh, which logs its
# arguments. Besides the PASS / WARN / FAIL paths, the tests assert that no
# transmit command was ever invoked and that the TX guard refuses them.
set -uo pipefail
HERE="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
SMOKE="$HERE/../../scripts/05-smoke-test.sh"
TOOLS=(lsusb rtl_test rtl_sdr airspy_info airspy_rx airspyhf_info airspyhf_rx hackrf_info hackrf_transfer bladeRF-cli SoapySDRUtil sdrbox)

W=$(mktemp -d); trap '[[ -n "${SMOKE_KEEP:-}" ]] || rm -rf "$W"' EXIT
FAILS=0; TESTS=0
pass() { TESTS=$((TESTS + 1)); printf 'ok   %s\n' "$1"; }
flunk() { TESTS=$((TESTS + 1)); FAILS=$((FAILS + 1)); printf 'FAIL %s\n' "$1"; [[ -n "${2:-}" ]] && sed 's/^/     | /' "$2" | tail -n 40; }
check() { # check <name> <command...>
  local name=$1; shift
  if "$@"; then pass "$name"; else flunk "$name" "${LAST_OUT:-}"; fi
}

# A PATH holding the system's tools minus any real SDR tool, plus the stubs.
BIN="$W/bin"; mkdir -p "$BIN"
for d in /usr/local/bin /usr/bin /bin; do
  for f in "$d"/*; do
    n=${f##*/}
    [[ -e "$BIN/$n" || " ${TOOLS[*]} " == *" $n "* ]] && continue
    ln -s "$f" "$BIN/$n" 2>/dev/null
  done
done
for t in "${TOOLS[@]}"; do ln -sf "$HERE/stub-tool.sh" "$BIN/$t"; done

# Fake sysfs: HackRF alone on controller 00:14.0; Airspy and bladeRF share 03:00.0.
SYS="$W/sys"; mkdir -p "$SYS/bus/usb/devices"
for spec in "1:0000:00:14.0:480" "3:0000:03:00.0:480" "4:0000:03:00.0:5000"; do
  IFS=: read -r bus pci1 pci2 pci3 speed <<<"$spec"; pci="$pci1:$pci2:$pci3"
  mkdir -p "$SYS/devices/pci0000:00/$pci/usb$bus"
  echo "$speed" > "$SYS/devices/pci0000:00/$pci/usb$bus/speed"
  ln -s "$SYS/devices/pci0000:00/$pci/usb$bus" "$SYS/bus/usb/devices/usb$bus"
done

CALLS="$W/calls.log"; : > "$CALLS"
RUN=0
smoke() { # smoke <scenario> [args...] -> sets RC, OUT, REPORT
  local scenario=$1; shift
  RUN=$((RUN + 1)); REPORT="$W/report-$RUN"; OUT="$W/out-$RUN.txt"; LAST_OUT="$OUT"
  : > "$W/calls-$RUN.log"
  env -i HOME="$W" PATH="$BIN" SMOKE_SCENARIO="$scenario" SMOKE_CALLS="$W/calls-$RUN.log" \
    SDRBOX_SYSFS="$SYS" SDRBOX_SMOKE_SECS=1 SDRBOX_RTL_RATE=4096 SDRBOX_AIRSPY_RATE=8192 \
    SDRBOX_HACKRF_RATE=8192 SDRBOX_BLADERF_RATE=8192 \
    bash "$SMOKE" --report-dir "$REPORT" "$@" > "$OUT" 2>&1
  RC=$?
  cat "$W/calls-$RUN.log" >> "$CALLS"
}
json() { # json <python expression over r>: evaluate against smoke-latest.json
  python3 -c "import json,sys; r=json.load(open(sys.argv[1])); sys.exit(0 if ($1) else 1)" "$REPORT/smoke-latest.json"
}
status_of() { # status_of <device> <check> -> prints the status from the report
  python3 -c "import json,sys; r=json.load(open(sys.argv[1]))
print(' '.join(x['status'] for x in r['results'] if x['device']==sys.argv[2] and x['check']==sys.argv[3]))" \
    "$REPORT/smoke-latest.json" "$1" "$2"
}
is() { [[ "$(status_of "$1" "$2")" == "$3" ]]; }

# ---------------------------------------------------------------- all radios healthy
smoke pass
check "healthy box exits 0" test "$RC" -eq 0
check "report is valid JSON with no FAIL" json 'r["summary"]["fail"] == 0 and r["transmit"] is False'
for d in rtlsdr nesdr airspy hackrf bladerf; do
  check "$d: signal PASS" is "$d" signal PASS
  check "$d: capture PASS" is "$d" capture PASS
done
check "rtlsdr picked by EEPROM name" grep -q 'RTL-SDR Blog V3 is index 0' "$OUT"
check "nesdr picked by EEPROM name" grep -q 'NooElec NESDR is index 1' "$OUT"
check "airspy firmware read" is airspy firmware PASS
check "bladeRF x115 FPGA read" is bladerf firmware PASS
check "XB-200 never enabled" is bladerf xb200 SKIP
check "Classic native UHF capture pinned to serial" grep -Fq 'bladeRF-cli -d *:serial=0123456789abcdef -e set frequency rx 433920000' "$W/calls-$RUN.log"
check "bladeRF on USB 3" is bladerf usb3 PASS
check "shared controller warned" grep -q 'controller 0000:03:00.0 shared by airspy (bus 3), bladerf (bus 4)' "$OUT"
check "lone HackRF controller passes" grep -qE 'placement +PASS +controller 0000:00:14.0: hackrf' "$OUT"
check "sdrbox devices and check run" is sdrbox check PASS
check "table printed" grep -qE '^DEVICE +CHECK +RESULT' "$OUT"

smoke micro --devices bladerf --no-sdrbox
check "bladeRF 2.0 micro identified" grep -q 'bladeRF 2.0 micro present' "$OUT"
check "bladeRF 2.0 FPGA loaded" is bladerf firmware PASS
check "bladeRF 2.0 receive capture" is bladerf capture PASS
check "bladeRF 2.0 USB bus detected" is bladerf usb3 PASS
check "bladeRF 2.0 skips XB-200" is bladerf xb200 SKIP
check "no bladeRF 1 accessory command on micro" bash -c "! grep -q 'xb 200' '$W/calls-$RUN.log'"

smoke legacy --devices bladerf --no-sdrbox --no-capture
check "old bladeRF FX3 USB identity" is bladerf usb PASS
check "old bladeRF USB 2 placement warned" is bladerf usb3 WARN
check "Classic x40 FPGA read" is bladerf firmware PASS
check "Classic J62 checked read-only" grep -Fxq 'bladeRF-cli -d *:serial=0123456789abcdef -e print smb_mode' "$W/calls-$RUN.log"
check "no capture on identify-only run" bash -c "! grep -q 'rx start' '$W/calls-$RUN.log'"

smoke zero --devices bladerf --no-sdrbox
check "all-zero serial skips stream" bash -c "grep -q 'unique bladeRF serial' '$OUT' && ! grep -q 'rx start' '$W/calls-$RUN.log'"

smoke duplicate --devices bladerf --no-sdrbox
check "same-model bladeRF pair refused" is bladerf usb FAIL
check "no access to ambiguous pair" bash -c "! grep -q '^bladeRF-cli ' '$W/calls-$RUN.log'"

for mode in Input Output Unavailable missing error conflict; do
  smoke "j62-$mode" --devices bladerf --no-sdrbox
  expected=SKIP
  case "$mode" in missing|error|conflict) expected=WARN ;; esac
  check "J62 $mode handled safely" is bladerf j62 "$expected"
  check "J62 $mode left alone" bash -c "! grep -q 'rx start' '$W/calls-$RUN.log'"
  if [[ "$mode" == Unavailable ]]; then
    check "no unverified XB-200 identification" grep -q 'expansion identity unknown' "$OUT"
  fi
done

smoke mixed --devices bladerf --no-sdrbox
check "mixed bladeRF types refused" is bladerf usb FAIL
check "no ambiguous bladeRF access" bash -c "! grep -q '^bladeRF-cli ' '$W/calls-$RUN.log'"

# ---------------------------------------------------------------- broken box
smoke fail
check "broken box exits 1" test "$RC" -eq 1
check "missing Airspy is FAIL" is airspy usb FAIL
check "HackRF missing is FAIL" is hackrf usb FAIL
check "dropped RTL samples are FAIL" is rtlsdr capture FAIL
check "flat bladeRF samples are FAIL" is bladerf signal FAIL
check "unconfigured sdrbox is WARN" is sdrbox check WARN
check "summary counts the failures" json 'r["summary"]["fail"] >= 4'

# ---------------------------------------------------------------- options
smoke pass --dry-run
check "dry run exits 0" test "$RC" -eq 0
check "dry run invokes no radio tool" test ! -s "$W/calls-$RUN.log"
check "dry run prints the plan" grep -q 'would run: hackrf_transfer -r' "$OUT"
check "dry run writes no report" test ! -e "$REPORT"

smoke pass --devices airspy --no-sdrbox
check "driver query is scoped to Airspy" grep -qx 'SoapySDRUtil --find=driver=airspy' "$W/calls-$RUN.log"
check "one Soapy query" test "$(grep -c '^SoapySDRUtil ' "$W/calls-$RUN.log")" = 1
check "--devices airspy exits 0" test "$RC" -eq 0
check "--devices airspy touches only the Airspy" bash -c "! grep -qvE '^(lsusb|airspy_info|airspy_rx|SoapySDRUtil) ' '$W/calls-$RUN.log'"

smoke pass --devices hackrf --no-capture --no-sdrbox
check "--no-capture skips hackrf_transfer" bash -c "! grep -q '^hackrf_transfer' '$W/calls-$RUN.log'"

smoke pass --devices nesdr,rtlsdr --no-capture --no-sdrbox
check "RTL and NESDR share one local query" test "$(grep -cx 'SoapySDRUtil --find=driver=rtlsdr' "$W/calls-$RUN.log")" = 1

smoke pass --devices nosuch
check "unknown device rejected" test "$RC" -ne 0

rm "$BIN/rtl_test"
smoke pass --devices rtlsdr --no-sdrbox
check "missing driver tool is FAIL" is rtlsdr tool FAIL
ln -s "$HERE/stub-tool.sh" "$BIN/rtl_test"

# ---------------------------------------------------------------- TX guard
guard() { # guard <cmd...> -> rc of rx_only, with the stubs on PATH
  : > "$W/guard.log"
  env -i HOME="$W" PATH="$BIN" SMOKE_CALLS="$W/guard.log" SMOKE_SOURCE_ONLY=1 \
    bash -c 'source "$0"; rx_only "$@"' "$SMOKE" "$@" >/dev/null 2>&1
}
refused() { guard "$@"; [[ $? -eq 97 && ! -s "$W/guard.log" ]]; }
allowed() { guard "$@"; [[ $? -eq 0 && -s "$W/guard.log" ]]; }
check "guard refuses hackrf_transfer -t" refused hackrf_transfer -t /tmp/x.bin -f 100000000
check "guard refuses hackrf_transfer -c (CW)" refused hackrf_transfer -c 127 -f 145000000
check "guard refuses hackrf_transfer -R" refused hackrf_transfer -R -t x
check "guard refuses bladeRF tx start" refused bladeRF-cli -e "tx config file=x; tx start"
check "guard refuses bladeRF set frequency tx" refused bladeRF-cli -e "set frequency tx 145M"
check "guard refuses bladeRF txvga gain" refused bladeRF-cli -e "set txvga1 -10"
check "guard refuses bladeRF script files" refused bladeRF-cli -s script.txt
check "guard refuses SoapySDR TX direction" refused SoapySDRUtil --args=driver=hackrf --rate=2e6 --direction=TX
check "guard allows hackrf_transfer -r" allowed hackrf_transfer -r /tmp/x -f 100000000 -n 10
check "guard allows bladeRF rx with a tmp path" allowed bladeRF-cli -e "rx config file=/tmp/tmp.5tx3/b.sc16 n=1; rx start"

# ---------------------------------------------------------------- 02-check-devices.sh
# The daily health check: radios held by a program are skipped (every ID of a
# type, every such device), and a hung radio tool is stopped.
CHECK="$HERE/../../scripts/02-check-devices.sh"
USYS="$W/usb"; mkdir -p "$USYS"
usbdev() { # usbdev <name> <vid:pid> <bus> <dev> [driver of interface 0]
  local d="$USYS/$1"; mkdir -p "$d/$1:1.0"
  echo "${2%%:*}" > "$d/idVendor"; echo "${2##*:}" > "$d/idProduct"
  echo "$3" > "$d/busnum"; echo "$4" > "$d/devnum"
  [[ -z ${5:-} ]] || ln -s "/sys/bus/usb/drivers/$5" "$d/$1:1.0/driver"
}
usbdev 1-1 0bda:2838 1 4 usbfs
usbdev 1-2 0bda:2832 1 6 usbfs
usbdev 4-1 2cf0:5250 4 2 usbfs
helpers() { SDRBOX_SYSFS_USB="$USYS" bash -c 'source "$0"; "$@"' "$HERE/../../scripts/lib.sh" "$@"; }
check "usb_all_busy: both RTL IDs held" helpers usb_all_busy 0bda:2838 0bda:2832
check "usb_all_busy: bladeRF 2.0 micro held" helpers usb_all_busy 2cf0:5246 1d50:6066 2cf0:5250
check "usb_all_busy: nothing plugged in is not busy" bash -c "! SDRBOX_SYSFS_USB='$USYS' bash -c 'source \"\$0\"; usb_all_busy 1d50:60a1' '$HERE/../../scripts/lib.sh'"
devcheck() { # devcheck <args...> -> RC, OUT (02-check-devices.sh with the stubs)
  RUN=$((RUN + 1)); OUT="$W/out-$RUN.txt"; LAST_OUT="$OUT"; : > "$W/calls-$RUN.log"
  env -i HOME="$W" PATH="$BIN" SMOKE_SCENARIO="${DEV_SCENARIO:-pass}" SMOKE_CALLS="$W/calls-$RUN.log" SMOKE_HANG="${HANG:-}" \
    SDRBOX_SYSFS_USB="$USYS" SDRBOX_LOG_DIR="$W/log" SDRBOX_TEST_SECS="${DEV_SECS:-1}" SDRBOX_TOOL_TIMEOUT=1 SDRBOX_STREAM_SLACK=1 \
    SDRBOX_BLADERF_RATE=8192 SDRBOX_AIRSPY_RATE=8192 SDRBOX_HACKRF_RATE=8192 bash "$CHECK" "$@" > "$OUT" 2>&1
  RC=$?
}
usbdev 4-2 2cf0:5246 4 3
DEV_SCENARIO=legacy devcheck bladerf
check "daily check supports x40" grep -q 'bladerf identify: x40' "$OUT"
check "daily check uses a serial and native UHF frequency" grep -Fq 'bladeRF-cli -d *:serial=0123456789abcdef -e set frequency rx 433920000' "$W/calls-$RUN.log"
DEV_SCENARIO=j62-Input devcheck bladerf
check "daily check preserves active J62" bash -c "grep -q 'preserving clock' '$OUT' && ! grep -q 'rx start' '$W/calls-$RUN.log'"
DEV_SCENARIO=duplicate devcheck bladerf
check "daily check refuses a pair" bash -c "[[ $RC == 1 ]] && ! grep -q '^bladeRF-cli ' '$W/calls-$RUN.log'"
devcheck rtlsdr
check "RTL sticks used by stations: WARN, exit 0" bash -c "[[ $RC == 0 ]] && grep -q 'rtlsdr identify: in use by another program' '$OUT'"
check "busy RTL sticks are not opened" bash -c "! grep -q '^rtl_test' '$W/calls-$RUN.log'"
rm "$USYS/1-2/1-2:1.0/driver"
devcheck rtlsdr
check "one free RTL stick of two is still tested" grep -q '^rtl_test -t' "$W/calls-$RUN.log"
DEV_SCENARIO=rtl-start devcheck rtlsdr
check "RTL: the loss that rtl_test always reports at its start is named, not a FAIL" bash -c "[[ $RC == 0 ]] && grep -q 'stream: no lost samples .*40 bytes at the start' '$OUT'"
DEV_SCENARIO=rtl-start-twice devcheck rtlsdr
check "RTL: a second loss at the start is a FAIL" bash -c "[[ $RC == 1 ]] && grep -q 'stream: 1 loss events' '$OUT'"
DEV_SECS=3 DEV_SCENARIO=rtl-late devcheck rtlsdr
check "RTL: a loss later in the stream is a FAIL" bash -c "[[ $RC == 1 ]] && grep -q 'stream: 1 loss events' '$OUT'"
start=$SECONDS; HANG=airspy_info devcheck airspy
check "a hung airspy_info is stopped and FAILs" bash -c "[[ $RC == 1 && $((SECONDS - start)) -lt 15 ]] && grep -q 'airspy identify: airspy_info could not open' '$OUT'"
DEV_SCENARIO=two-airspys devcheck airspy --together
check "two Airspys are both identified and streamed" bash -c "[[ $RC == 0 ]] && grep -q 'airspy#1693 stream: 8192 S/s' '$OUT' && grep -q 'airspy#E8F6 stream: 8192 S/s' '$OUT'"
check "each Airspy is opened by its serial" bash -c "grep -q '^airspy_rx -s 0xA74068C82F531693 ' '$W/calls-$RUN.log' && grep -q '^airspy_rx -s 0xB7F3B2C9A1D0E8F6 ' '$W/calls-$RUN.log'"
DEV_SCENARIO=hf-plus devcheck airspyhf
check "an Airspy HF+ is identified and streams at a rate every firmware has" bash -c "[[ $RC == 0 ]] && grep -q 'airspyhf identify: 1 receiver' '$OUT' && grep -q '^airspyhf_rx .*-a 768000 ' '$W/calls-$RUN.log'"
DEV_SCENARIO=pass devcheck all
check "a box without an HF+ is not blamed for it" bash -c "! grep -q airspyhf '$OUT'"
start=$SECONDS; HANG=hackrf_transfer devcheck hackrf
check "a hung hackrf_transfer is stopped and FAILs" bash -c "[[ $RC == 1 && $((SECONDS - start)) -lt 20 ]] && grep -q 'hackrf_transfer hung' '$OUT'"

# ---------------------------------------------------------------- never transmitted
check "no XB or clock changes in any run" bash -c "! grep -Ei '^bladeRF-cli .*([ ;]xb |set (smb_mode|vctcxo_tamer))' '$CALLS'"
check "no transmit command in any run" bash -c "! grep -E '^hackrf_transfer .*(^| )-(t|c|R)|^bladeRF-cli .*(^|[ ;])tx|direction=TX' '$CALLS'"
check "some captures did run" grep -q '^hackrf_transfer -r' "$CALLS"

echo
if [[ $FAILS -eq 0 ]]; then echo "All $TESTS smoke-test checks passed."; exit 0; fi
echo "$FAILS of $TESTS smoke-test checks failed."; exit 1
