#!/usr/bin/env bash
# Identify and stream-test the SDRs in this box.
#
# Usage:
#   ./02-check-devices.sh <rtlsdr|airspy|airspyhf|hackrf|bladerf|all> [--together] [--quick]
#     --together  run the stream tests of all devices at the same time (USB load test)
#     --quick     short streams; used by the daily health-check timer
#
# `all` leaves out an Airspy HF+ that is not plugged in: few boxes have one.
#
# Exit code: 0 if every requested check passed, 1 otherwise.
# Results are appended to $SDRBOX_LOG_DIR/health.log as one line per check.
set -uo pipefail
cd "$(dirname "$(readlink -f "$0")")" || exit 1
# shellcheck source=lib.sh
source ./lib.sh

TARGET="${1:-all}"; shift || true
TOGETHER=0; QUICK=0
for a in "$@"; do
  case "$a" in
    --together) TOGETHER=1 ;;
    --quick)    QUICK=1 ;;
    *) die "Unknown option: $a" ;;
  esac
done

# Test settings (override from the environment)
SECS="${SDRBOX_TEST_SECS:-$([[ $QUICK == 1 ]] && echo 10 || echo 60)}"
RTL_RATE="${SDRBOX_RTL_RATE:-2400000}"
AIRSPY_RATE="${SDRBOX_AIRSPY_RATE:-10000000}"
HACKRF_RATE="${SDRBOX_HACKRF_RATE:-20000000}"
BLADERF_RATE="${SDRBOX_BLADERF_RATE:-10000000}"
TEST_FREQ_HZ="${SDRBOX_TEST_FREQ_HZ:-100000000}"   # 100 MHz, receive only
# A radio tool that hangs (a radio stuck mid-reset, a USB port gone bad) must
# not hold the daily health check forever: identify steps get TOOL_SECS, a
# stream twice its length plus STREAM_SLACK (FPGA load, USB set-up).
TOOL_SECS="${SDRBOX_TOOL_TIMEOUT:-60}"
STREAM_SLACK="${SDRBOX_STREAM_SLACK:-60}"
stream_limit() { echo $((SECS * 2 + STREAM_SLACK)); }
# limited <seconds> <command...>: run it, killed after <seconds> (exit 124).
limited() { local t=$1; shift; timeout --kill-after=5 "$t" "$@"; }

# The shared log is group plugdev, mode 0664 (tmpfiles-sdr-box.conf). Without
# write access to it, keep a personal log instead of failing every check.
umask 002
LOG_DIR="$SDRBOX_LOG_DIR"; mkdir -p "$LOG_DIR" 2>/dev/null || true
LOG="$LOG_DIR/health.log"
if ! { [[ -w "$LOG" ]] || { [[ ! -e "$LOG" && -w "$LOG_DIR" ]]; }; }; then
  LOG_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/sdr-box"; LOG="$LOG_DIR/health.log"
  warn "No write access to $SDRBOX_LOG_DIR/health.log (are you in group plugdev? log out and in after the install); logging to $LOG"
fi
mkdir -p "$LOG_DIR"
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT

record() { # record <device> <check> <PASS|FAIL|WARN> <detail>
  printf '%s\t%s\t%s\t%s\t%s\n' "$(date -Is)" "$1" "$2" "$3" "$4" >> "$LOG"
  case "$3" in
    PASS) ok   "$1 $2: $4" ;;
    WARN) warn "$1 $2: $4" ;;
    *)    fail "$1 $2: $4"; touch "$TMP/failed" "$TMP/step_failed" ;;
  esac
}

# ---------------------------------------------------------------- RTL-SDR
rtl_list() { limited "$TOOL_SECS" rtl_test -t 2>&1; }
rtl_count() { rtl_list | sed -n 's/^Found \([0-9]\+\) device.*/\1/p'; }

rtlsdr_identify() {
  local id=$USB_RTLSDR
  usb_present "$id" || { id=$USB_RTLSDR_ALT; usb_present "$id"; } || { record rtlsdr identify FAIL "no RTL2832U on USB"; return; }
  local n; n=$(rtl_count); n=${n:-0}
  if [[ $n -lt 1 ]]; then
    local why; why=$(holder_hint "$id")
    record rtlsdr identify FAIL "driver sees no device${why:+: $why}${why:- (blacklist applied? rebooted?)}"; return
  fi
  rtl_list | grep -E '^\s+[0-9]+:' | sed 's/^ */  /'
  local serials; serials=$(rtl_list | grep -E '^\s+[0-9]+:' | sed 's/.*SN: *//' | sort)
  if [[ $n -ge 2 && -n "$(uniq -d <<<"$serials")" ]]; then
    record rtlsdr identify WARN "$n sticks but duplicate serials; set unique ones with: sdrbox rtl-serial (one stick plugged in at a time)"
  else
    record rtlsdr identify PASS "$n stick(s), serials: $(tr '\n' ' ' <<<"$serials")"
  fi
}

# rtl_losses <file>: "<loss events> <bytes at the start>". rtl_test reports one small
# loss about 50 ms after it began to read, on a healthy stick too (seen in every run on a
# real one): what the stick still held from before. Only that one, in the first second,
# is not counted. Each line of the file starts with the time in microseconds.
rtl_losses() {
  awk '/Reading samples/ && !began { began = $1 }
    /lost at least/ {
      if (began && !start && $1 - began <= 1000000) { start = $(NF - 1); next }
      n++ }
    END { print n + 0, start + 0 }' "$1"
}

rtl_stream_one() { # index
  local i=$1 out="$TMP/rtl$1.txt" line lost start
  timeout --signal=INT --kill-after=10 "$SECS" stdbuf -oL rtl_test -d "$i" -s "$RTL_RATE" 2>&1 |
    while IFS= read -r line; do printf '%s %s\n' "${EPOCHREALTIME//[!0-9]/}" "$line"; done >"$out"
  read -r lost start < <(rtl_losses "$out")
  if [[ $lost -gt 0 ]]; then
    record "rtlsdr#$i" stream FAIL "$lost loss events at $RTL_RATE S/s over ${SECS}s"
  elif grep -q 'usb_claim_interface' "$out" && usb_any_busy "$USB_RTLSDR" "$USB_RTLSDR_ALT"; then
    # Several sticks, some used by stations: rtl_test cannot claim those.
    record "rtlsdr#$i" stream WARN "in use by another program (an sdrbox station, OpenWebRX+ or SDR++); not tested"
  elif grep -qiE 'Failed|No supported devices|usb_claim_interface' "$out"; then
    record "rtlsdr#$i" stream FAIL "$(grep -iE 'Failed|No supported|usb_claim' "$out" | head -n1 | cut -d' ' -f2-)"
  else
    [[ $start == 0 ]] && start="" || start=" ($start bytes at the start, as rtl_test always reports)"
    record "rtlsdr#$i" stream PASS "no lost samples at $RTL_RATE S/s over ${SECS}s$start"
  fi
}

rtlsdr_stream() {
  local n; n=$(rtl_count); n=${n:-0}
  for ((i = 0; i < n; i++)); do rtl_stream_one "$i" & done
  wait
}

# ---------------------------------------------------------------- Airspy R2
# airspy_info lists every board that is free. AIRSPYS holds "name, serial, rate, firmware"
# of each: two boards are told apart by the end of their serial number. The rate is the
# highest the board lists (10 MS/s on an R2, 6 on a Mini) unless SDRBOX_AIRSPY_RATE is set.
AIRSPYS=()
airspy_identify() {
  usb_present "$USB_AIRSPY" || { record airspy identify FAIL "no Airspy on USB"; return; }
  local out board name fw; out=$(limited "$TOOL_SECS" airspy_info 2>&1)
  grep -E 'Board ID|Firmware|Serial' <<<"$out" | sed 's/^/  /'
  mapfile -t AIRSPYS < <(awk -v fixed="${SDRBOX_AIRSPY_RATE:-0}" -v usual="$AIRSPY_RATE" '
    /Firmware Version/ { n++; sub(/^[^:]*: */, ""); fw[n] = $0 }
    /Serial Number: 0x/ { sn[n] = $NF }
    /MSPS/ && $1 * 1e6 > rate[n] { rate[n] = $1 * 1e6 }
    END { for (i = 1; i <= n; i++)
      printf "%s\t%s\t%d\t%s\n", (n > 1 ? "airspy#" substr(sn[i], length(sn[i]) - 3) : "airspy"),
        (sn[i] == "" ? "-" : sn[i]), (fixed || !rate[i] ? usual : rate[i]), fw[i] }' <<<"$out")
  if [[ ${#AIRSPYS[@]} == 0 ]]; then
    local why; why=$(holder_hint "$USB_AIRSPY")
    record airspy identify FAIL "airspy_info could not open the device${why:+: $why}"; return
  fi
  for board in "${AIRSPYS[@]}"; do
    IFS=$'\t' read -r name _ _ fw <<<"$board"
    if grep -q 'rc10' <<<"$fw"; then record "$name" identify PASS "firmware $fw"
    else record "$name" identify WARN "firmware $fw; current is v1.0.0-rc10-6 (see: sdrbox firmware flash airspy)"; fi
  done
}

airspy_stream_one() { # name serial rate
  local name=$1 rate=$3 out="$TMP/$1.txt" t0 t1 pick=()
  local n=$((rate * SECS))
  [[ $2 == - ]] || pick=(-s "$2")
  t0=$(date +%s.%N)
  limited "$(stream_limit)" airspy_rx "${pick[@]}" -r /dev/null -f "$((TEST_FREQ_HZ / 1000000))" -a "$rate" -t 2 -n "$n" >"$out" 2>&1
  local rc=$?; t1=$(date +%s.%N)
  local took; took=$(awk -v a="$t0" -v b="$t1" 'BEGIN{printf "%.1f", b-a}')
  if [[ $rc -eq 124 || $rc -eq 137 ]]; then record "$name" stream FAIL "airspy_rx hung: stopped after $(stream_limit)s"
  elif [[ $rc -ne 0 ]]; then record "$name" stream FAIL "airspy_rx exit $rc: $(tail -n1 "$out")"
  elif awk -v t="$took" -v s="$SECS" 'BEGIN{exit !(t > s*1.15 + 2)}'; then
    record "$name" stream WARN "took ${took}s for ${SECS}s of samples: USB or CPU is falling behind"
  else record "$name" stream PASS "$rate S/s for ${SECS}s in ${took}s"; fi
}

airspy_stream() { # one after the other, or all at once with --together
  local board name serial rate
  for board in "${AIRSPYS[@]}"; do
    IFS=$'\t' read -r name serial rate _ <<<"$board"
    if [[ $TOGETHER == 1 ]]; then airspy_stream_one "$name" "$serial" "$rate" &
    else airspy_stream_one "$name" "$serial" "$rate"; fi
  done
  wait
}

# ---------------------------------------------------------------- Airspy HF+
AIRSPYHF_RATE="${SDRBOX_AIRSPYHF_RATE:-768000}"  # every firmware has it
airspyhf_identify() {
  usb_present "$USB_AIRSPYHF" || { record airspyhf identify FAIL "no Airspy HF+ on USB"; return; }
  local out n; out=$(limited "$TOOL_SECS" airspyhf_info 2>&1)
  grep -E 'S/N|Part ID|Firmware' <<<"$out" | sed 's/^/  /'
  n=$(grep -cE '^[[:space:]]*(S/N|Serial Number): *0x' <<<"$out")
  if [[ $n -eq 0 ]]; then
    local why; why=$(holder_hint "$USB_AIRSPYHF")
    record airspyhf identify FAIL "airspyhf_info could not open the device${why:+: $why}"
  else record airspyhf identify PASS "$n receiver(s)"; fi
}

airspyhf_stream() {
  local out="$TMP/airspyhf.txt" t0 t1 took rc
  t0=$(date +%s.%N)
  limited "$(stream_limit)" airspyhf_rx -r /dev/null -f "$(awk -v f="$TEST_FREQ_HZ" 'BEGIN{print f / 1e6}')" \
    -a "$AIRSPYHF_RATE" -n $((AIRSPYHF_RATE * SECS)) >"$out" 2>&1
  rc=$?; t1=$(date +%s.%N)
  took=$(awk -v a="$t0" -v b="$t1" 'BEGIN{printf "%.1f", b-a}')
  if [[ $rc -eq 124 || $rc -eq 137 ]]; then record airspyhf stream FAIL "airspyhf_rx hung: stopped after $(stream_limit)s"
  elif [[ $rc -ne 0 ]]; then record airspyhf stream FAIL "airspyhf_rx exit $rc: $(tail -n1 "$out")"
  elif awk -v t="$took" -v s="$SECS" 'BEGIN{exit !(t > s*1.15 + 2)}'; then
    record airspyhf stream WARN "took ${took}s for ${SECS}s of samples: USB or CPU is falling behind"
  else record airspyhf stream PASS "$AIRSPYHF_RATE S/s for ${SECS}s in ${took}s"; fi
}

# ---------------------------------------------------------------- HackRF One + PortaPack
hackrf_identify() {
  if usb_present "$USB_HACKRF_DFU"; then
    record hackrf identify FAIL "HackRF is in DFU recovery mode; see docs/firmware.md"; return
  fi
  usb_present "$USB_HACKRF" || {
    record hackrf identify FAIL "no HackRF on USB. With PortaPack: start the HackRF mode app on the PortaPack first"; return; }
  local out; out=$(limited "$TOOL_SECS" hackrf_info 2>&1)
  echo "$out" | grep -E 'Board ID|Firmware|Hardware Revision|Serial' | sed 's/^/  /'
  if grep -q 'Firmware Version' <<<"$out"; then
    record hackrf identify PASS "firmware $(sed -n 's/.*Firmware Version: *//p' <<<"$out" | head -n1) (Mayhem in HackRF mode is expected)"
  else
    local why; why=$(holder_hint "$USB_HACKRF")
    record hackrf identify FAIL "hackrf_info could not open the device${why:+: $why}"
  fi
}

hackrf_stream() {
  local n=$((HACKRF_RATE * SECS)) out="$TMP/hackrf.txt"
  limited "$(stream_limit)" hackrf_transfer -r /dev/null -f "$TEST_FREQ_HZ" -s "$HACKRF_RATE" -n "$n" >"$out" 2>&1
  local rc=$?
  # Lines look like: "38.1 MiB / 1.000 sec = 38.1 MiB/second ..."; skip the first (warm-up).
  local min; min=$(grep -oE '[0-9.]+ MiB/second' "$out" | awk 'NR>1{v=$1+0; if(m==""||v<m)m=v} END{print m}')
  local want; want=$(awk -v r="$HACKRF_RATE" 'BEGIN{printf "%.1f", r*2/1048576*0.95}')
  if [[ $rc -eq 124 || $rc -eq 137 ]]; then record hackrf stream FAIL "hackrf_transfer hung: stopped after $(stream_limit)s"
  elif [[ $rc -ne 0 ]]; then record hackrf stream FAIL "hackrf_transfer exit $rc: $(tail -n1 "$out")"
  elif [[ -z "$min" ]]; then record hackrf stream WARN "finished, but no rate lines to judge"
  elif awk -v m="$min" -v w="$want" 'BEGIN{exit !(m < w)}'; then
    record hackrf stream FAIL "slowest second ${min} MiB/s, need ${want}: give HackRF its own USB port or controller"
  else record hackrf stream PASS "$HACKRF_RATE S/s for ${SECS}s, slowest second ${min} MiB/s"; fi
}

# ---------------------------------------------------------------- bladeRF Classic and 2.0 micro
BLADERF_SERIAL=""
BLADERF_FREQ="${SDRBOX_TEST_FREQ_HZ:-433920000}"
bladerf_identify() {
  local found out serial size model mode fpga fx3 info
  if ! found=$(bladerf_usb_id); then
    record bladerf identify FAIL "$found"
    return
  fi
  # Opening a bladeRF loads its FPGA (several seconds). TOOL_SECS covers it.
  if ! out=$(limited "$TOOL_SECS" bladeRF-cli -e version -e info 2>&1); then
    record bladerf identify FAIL "cannot query the bladeRF firmware"
    return
  fi
  grep -E 'FPGA|Firmware|libbladeRF|Serial|USB bus|USB speed|size' <<<"$out" | sed 's/^/  /'
  if grep -qi 'FPGA.*not loaded\|FPGA version:.*Unknown' <<<"$out" || ! grep -qi 'FPGA version:' <<<"$out"; then
    record bladerf identify FAIL "FPGA not loaded, check the board image in /usr/share/Nuand/bladeRF"
    return
  fi
  info=$out
  fpga=$(bladerf_field "fpga version" <<<"$info")
  fx3=$(bladerf_field "firmware version" <<<"$info")
  serial=$(bladerf_field "serial" <<<"$out")
  size=$(bladerf_field "fpga size" <<<"$out")
  size=${size%% *}
  if [[ ! "$serial" =~ ^[a-fA-F0-9]{8,32}$ || "$serial" =~ ^0+$ ]]; then
    record bladerf identify WARN "cannot confirm a unique bladeRF serial, skipping stream"
    return
  fi
  if [[ $found == "$USB_BLADERF2" ]]; then
    model="bladeRF 2.0 micro"
  elif [[ $size == 40 || $size == 115 ]]; then
    model="x$size"
    mode=""
    if out=$(limited "$TOOL_SECS" bladeRF-cli -d "*:serial=$serial" -e "print smb_mode" 2>&1); then
      mode=$(bladerf_field "smb mode" <<<"$out")
    fi
    if [[ ${mode,,} != disabled ]]; then
      record bladerf identify WARN "$model J62 ${mode:-unknown}, preserving clock and skipping stream"
      return
    fi
  else
    record bladerf identify WARN "cannot verify a Classic x40 or x115, skipping stream"
    return
  fi
  if ! bladerf_native_frequency "$BLADERF_FREQ" "$found"; then
    record bladerf identify WARN "choose a native frequency for $model, skipping stream"
    return
  fi
  BLADERF_SERIAL=$serial
  record bladerf identify PASS "$model, FPGA $fpga, firmware $fx3"
  grep -qi 'USB speed:.*Super' <<<"$info" || warn "bladeRF is not on a USB 3 port: move it to a rear blue port"
}

bladerf_stream() {
  [[ -n $BLADERF_SERIAL ]] || return 0
  local n=$((BLADERF_RATE * SECS)) out="$TMP/bladerf.txt" t0 t1
  t0=$(date +%s.%N)
  limited "$(stream_limit)" bladeRF-cli -d "*:serial=$BLADERF_SERIAL" -e "set frequency rx $BLADERF_FREQ; set samplerate rx $BLADERF_RATE; \
rx config file=/dev/null format=bin n=$n; rx start; rx wait" >"$out" 2>&1
  local rc=$?; t1=$(date +%s.%N)
  local took; took=$(awk -v a="$t0" -v b="$t1" 'BEGIN{printf "%.1f", b-a}')
  if [[ $rc -eq 124 || $rc -eq 137 ]]; then record bladerf stream FAIL "bladeRF-cli hung: stopped after $(stream_limit)s"
  elif [[ $rc -ne 0 ]] || grep -qiE 'error|timed out|overrun' "$out"; then
    record bladerf stream FAIL "$(grep -iE 'error|timed out|overrun' "$out" | head -n1)"
  elif awk -v t="$took" -v s="$SECS" 'BEGIN{exit !(t > s*1.15 + 5)}'; then
    record bladerf stream WARN "took ${took}s for ${SECS}s of samples"
  else record bladerf stream PASS "$BLADERF_RATE S/s for ${SECS}s in ${took}s"; fi
}

# ---------------------------------------------------------------- run
case "$TARGET" in
  rtlsdr|airspy|airspyhf|hackrf|bladerf) DEVICES=("$TARGET") ;;
  all) DEVICES=(rtlsdr airspy hackrf bladerf)
       if usb_present "$USB_AIRSPYHF"; then DEVICES+=(airspyhf); fi ;;
  *) die "Device must be rtlsdr, airspy, airspyhf, hackrf, bladerf or all" ;;
esac

# A radio another program streams from (an sdrbox station, OpenWebRX+, SDR++)
# cannot be opened for a test, but it is not broken: say who has it and skip
# it, instead of a FAIL every day while a station runs.
# Every ID a device type can have; it is skipped when a program holds every
# such device (one free RTL stick of two is still tested).
declare -A USB_ID=([rtlsdr]="$USB_RTLSDR $USB_RTLSDR_ALT" [airspy]="$USB_AIRSPY" [airspyhf]="$USB_AIRSPYHF" [hackrf]="$USB_HACKRF"
                   [bladerf]="$USB_BLADERF1 $USB_BLADERF1_OLD $USB_BLADERF2")
busy_skip() { # busy_skip <device>: true (and a WARN) when another program has it open
  local ids=${USB_ID[$1]:-} who
  # shellcheck disable=SC2086  # one argument per ID
  [[ -n $ids ]] && usb_all_busy $ids || return 1
  # shellcheck disable=SC2086
  who=$(usb_user $ids)
  record "$1" identify WARN "in use by another program${who:+ (pid $who)}: an sdrbox station, OpenWebRX+ or SDR++; not tested"
  return 0
}

info "Identify"
PRESENT=(); BUSY=()
for d in "${DEVICES[@]}"; do
  rm -f "$TMP/step_failed"
  if busy_skip "$d"; then BUSY+=("$d"); continue; fi
  "${d}_identify"
  [[ -e "$TMP/step_failed" ]] || PRESENT+=("$d")
done

if [[ ${#PRESENT[@]} -eq 0 ]]; then
  [[ ${#BUSY[@]} -gt 0 && ! -e "$TMP/failed" ]] && { ok "Every radio found is in use (${BUSY[*]}); nothing to test."; exit 0; }
  fail "No device passed identify; skipping stream tests."; exit 1
fi

if [[ $TOGETHER == 1 ]]; then
  info "Streaming ${PRESENT[*]} at the same time for ${SECS}s"
  for d in "${PRESENT[@]}"; do "${d}_stream" & done
  wait
else
  for d in "${PRESENT[@]}"; do info "Streaming $d for ${SECS}s"; "${d}_stream"; done
fi

info "SoapySDR view"
# One find per tested driver: a bare --find also probes desktop audio
# (Pulse/JACK/ALSA errors in the journal), SSDP on the LAN and every other
# installed module (#117).
if have SoapySDRUtil; then
  for d in "${PRESENT[@]}"; do
    SoapySDRUtil --find="driver=$d" 2>/dev/null | grep -E 'driver|serial|label' | sed 's/^/  /'
  done
fi

echo
if [[ ! -e "$TMP/failed" ]]; then ok "All checks passed. Log: $LOG"; exit 0; fi
fail "Some checks failed. Log: $LOG"; exit 1
