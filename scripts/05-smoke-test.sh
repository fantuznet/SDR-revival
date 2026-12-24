#!/usr/bin/env bash
# Hardware smoke test: run once the radios are plugged in. RECEIVE ONLY.
#
# Usage:
#   ./05-smoke-test.sh [--devices LIST] [--secs N] [--report-dir DIR]
#                      [--no-capture] [--no-sdrbox] [--dry-run]
#     --devices LIST   comma-separated subset of: rtlsdr,nesdr,airspy,bladerf,hackrf
#                      (default: all five)
#     --secs N         seconds of samples per capture (default 3)
#     --report-dir DIR where the JSON report goes (default $SDRBOX_LOG_DIR,
#                      i.e. /var/log/sdr-box; falls back to ~/.local/state/sdr-box)
#     --no-capture     identify only, no sample captures
#     --no-sdrbox      skip `sdrbox devices` and `sdrbox check`
#     --dry-run        print the plan (every command it would run) and exit
#
# For each device: USB presence (lsusb IDs), driver tool, firmware / FPGA
# version, a short receive capture checked for dropped samples and a non-flat
# signal, and USB controller placement (warns when several high-rate radios
# share one controller). The bladeRF check never enables an expansion or changes J62.
# Then `sdrbox devices` and `sdrbox check` if sdrbox is installed.
#
# Output: a PASS / WARN / FAIL table, and smoke-<time>.json plus
# smoke-latest.json in the report directory. Exit code 1 if any check FAILed.
#
# THIS SCRIPT NEVER TRANSMITS. Every radio command goes through rx_only(),
# which refuses anything that could key a transmitter (hackrf_transfer -t/-c,
# any bladeRF-cli "tx" command, SoapySDR TX direction). Do not bypass it.
set -uo pipefail
SMOKE_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
# shellcheck source=lib.sh
source "$SMOKE_DIR/lib.sh"

ALL_DEVICES=(rtlsdr nesdr airspy bladerf hackrf)
SECS="${SDRBOX_SMOKE_SECS:-3}"
TEST_FREQ_HZ="${SDRBOX_TEST_FREQ_HZ:-100000000}"   # 100 MHz FM broadcast band: always something there
RTL_RATE="${SDRBOX_RTL_RATE:-2400000}"
AIRSPY_RATE="${SDRBOX_AIRSPY_RATE:-10000000}"
HACKRF_RATE="${SDRBOX_HACKRF_RATE:-10000000}"
BLADERF_RATE="${SDRBOX_BLADERF_RATE:-10000000}"
SYSFS="${SDRBOX_SYSFS:-/sys}"
REPORT_DIR="$SDRBOX_LOG_DIR"
DRY_RUN=0; CAPTURE=1; RUN_SDRBOX=1; DEVICES=()

# ---------------------------------------------------------------- TX guard
# The one gate every radio command passes through. Refuses (exit 97, nothing
# run) any command line that could transmit. Kept deliberately broad.
tx_refused() { # tx_refused <cmd> <args...> -> 0 if the command could transmit
  local cmd=${1##*/} a; shift
  case "$cmd" in
    hackrf_transfer)
      # -t file: transmit, -c amplitude: CW transmit, -R: repeat transmit
      for a in "$@"; do [[ "$a" == -t* || "$a" == -c* || "$a" == -R* ]] && return 0; done ;;
    bladeRF-cli)
      # any word starting with "tx" in an -e script ("tx start", "set
      # frequency tx", "txvga1"...), or a script file (-s) we cannot inspect
      local w words
      for a in "$@"; do
        [[ "$a" == -s* ]] && return 0
        read -r -a words <<<"${a//;/ }"
        for w in "${words[@]}"; do [[ "${w,,}" == tx* ]] && return 0; done
      done ;;
    SoapySDRUtil)
      for a in "$@"; do grep -qiE 'direction=?\s*tx|--direction=tx' <<<"$a" && return 0; done ;;
    hackrf_cpldjtag|hackrf_spiflash|airspy_spiflash|rtl_eeprom)
      return 0 ;;   # flashing tools: not part of a smoke test either
  esac
  return 1
}

rx_only() { # rx_only <cmd> <args...>: run a radio command after the TX guard
  if tx_refused "$@"; then
    printf '[GUARD] refused, could transmit: %s\n' "$*" >&2
    return 97
  fi
  if [[ ${1##*/} == bladeRF-cli ]]; then
    timeout -k 2s "$((SECS + 20))s" "$@"
  elif [[ ${1##*/} == SoapySDRUtil ]]; then
    timeout -k 2s 10s "$@"
  else
    "$@"
  fi
}

plan() { local c; for c in "$@"; do printf '  would run: %s\n' "$c"; done; }

# ---------------------------------------------------------------- results
RESULTS=()   # "device<TAB>check<TAB>STATUS<TAB>detail"
record() { # record <device> <check> <PASS|WARN|FAIL|SKIP> <detail>
  local detail=${4//$'\t'/ }; detail=${detail//$'\n'/ }
  RESULTS+=("$1"$'\t'"$2"$'\t'"$3"$'\t'"$detail")
  case "$3" in
    PASS) ok "$1 $2: $detail" ;;
    WARN|SKIP) warn "$1 $2: $detail" ;;
    *) fail "$1 $2: $detail" ;;
  esac
}

json_str() {
  local s=${1//\\/\\\\}
  s=${s//\"/\\\"}; s=${s//$'\t'/\\t}; s=${s//$'\n'/\\n}
  printf '"%s"' "$(tr -d '\000-\037' <<<"$s")"
}

# ---------------------------------------------------------------- helpers
bus_of() { # bus_of <vid:pid> -> bus number of the first match
  lsusb -d "$1" 2>/dev/null | sed -n 's/^Bus 0*\([0-9]\+\) Device.*/\1/p' | head -n1
}
controller_of_bus() { # PCI address of the host controller behind usb<bus>
  local p; p=$(readlink -f "$SYSFS/bus/usb/devices/usb$1" 2>/dev/null) || return 1
  [[ -n "$p" ]] || return 1
  basename "$(dirname "$p")"
}
bus_speed() { cat "$SYSFS/bus/usb/devices/usb$1/speed" 2>/dev/null; }

# iq_stats <file> <u8|s8|s16>: "min max" over the first MiB of samples
iq_stats() {
  local t; case "$2" in u8) t=u1 ;; s8) t=d1 ;; *) t=d2 ;; esac
  head -c 1048576 "$1" | od -An -v -t "$t" | awk '
    { for (i = 1; i <= NF; i++) { v = $i + 0; if (n == 0 || v < lo) lo = v; if (n == 0 || v > hi) hi = v; n++ } }
    END { if (n == 0) print "0 0"; else print lo, hi }'
}

# judge_capture <dev> <file> <expected-bytes> <u8|s8|s16> <log> <rc> <seconds-taken>
judge_capture() {
  local dev=$1 file=$2 want=$3 fmt=$4 log=$5 rc=$6 took=$7 size lo hi min_range
  if [[ $rc -ne 0 ]]; then record "$dev" capture FAIL "exit $rc: $(tail -n1 "$log" 2>/dev/null)"; return; fi
  if grep -qiE 'lost at least|samples lost|overrun|dropped [1-9]|discontinuit|timed out' "$log" 2>/dev/null; then
    record "$dev" capture FAIL "dropped samples: $(grep -iE 'lost|overrun|dropped|discontinuit|timed out' "$log" | head -n1)"; return
  fi
  size=$(stat -c %s "$file" 2>/dev/null || echo 0)
  if [[ $size -lt $want ]]; then
    record "$dev" capture FAIL "short capture: $size of $want bytes (samples dropped)"; return
  fi
  read -r lo hi <<<"$(iq_stats "$file" "$fmt")"
  case "$fmt" in u8|s8) min_range=4 ;; *) min_range=16 ;; esac
  if (( hi - lo < min_range )); then
    record "$dev" signal FAIL "flat samples (range $lo..$hi): no signal, antenna or gain problem"
  else
    record "$dev" signal PASS "sample range $lo..$hi at $((TEST_FREQ_HZ / 1000000)) MHz"
  fi
  if awk -v t="$took" -v s="$SECS" 'BEGIN{exit !(t > s*1.5 + 5)}'; then
    record "$dev" capture WARN "$size bytes but took ${took}s for ${SECS}s: USB or CPU falling behind"
  else
    record "$dev" capture PASS "$size bytes in ${took}s, no drops reported"
  fi
}

timed() { # timed <outvar> <cmd...>: run, store elapsed seconds in outvar, return rc
  local __v=$1; shift; local t0 t1 rc
  t0=$(date +%s.%N); "$@"; rc=$?; t1=$(date +%s.%N)
  printf -v "$__v" '%s' "$(awk -v a="$t0" -v b="$t1" 'BEGIN{printf "%.1f", b-a}')"
  return $rc
}

need_tool() { # need_tool <dev> <tool>
  if have "$2"; then record "$1" tool PASS "$2 found"; return 0; fi
  record "$1" tool FAIL "$2 not installed (sudo ./scripts/01-install.sh)"; return 1
}

# ---------------------------------------------------------------- RTL-SDR (V3 and NESDR)
RTL_LIST=""
rtl_list() { [[ -n "$RTL_LIST" ]] || RTL_LIST=$(rtl_test -t 2>&1 | grep -E '^\s+[0-9]+:' || true); printf '%s\n' "$RTL_LIST"; }
rtl_index_for() { # rtl_index_for <rtlsdr|nesdr>: index by EEPROM name, else a generic stick
  local pat other line
  if [[ $1 == rtlsdr ]]; then pat='blog'; other='nooelec|nesdr'; else pat='nooelec|nesdr'; other='blog'; fi
  line=$(rtl_list | grep -iE "$pat" | head -n1)
  if [[ -n "$line" ]]; then sed 's/^ *\([0-9]\+\):.*/\1/' <<<"$line"; return 0; fi
  # Generic EEPROM ("Realtek, RTL2838UHIDIR"): V3 takes the first, NESDR the second.
  local generic; generic=$(rtl_list | grep -viE "$other" | sed 's/^ *\([0-9]\+\):.*/\1/')
  if [[ $1 == rtlsdr ]]; then head -n1 <<<"$generic"; else sed -n 2p <<<"$generic"; fi
  return 1
}

smoke_rtl() { # smoke_rtl <rtlsdr|nesdr>
  local dev=$1 name idx
  [[ $dev == rtlsdr ]] && name="RTL-SDR Blog V3" || name="NooElec NESDR"
  if [[ $DRY_RUN == 1 ]]; then
    plan "lsusb -d $USB_RTLSDR" "rtl_test -t   (pick the $name by EEPROM name)" "rtl_test -d <index> -t" \
      "rtl_sdr -d <index> -f $TEST_FREQ_HZ -s $RTL_RATE -n $((RTL_RATE * SECS)) <tmpfile>"
    return
  fi
  if ! usb_present "$USB_RTLSDR"; then record "$dev" usb FAIL "no RTL2832U ($USB_RTLSDR) on USB"; return; fi
  record "$dev" usb PASS "RTL2832U $USB_RTLSDR present"
  need_tool "$dev" rtl_test || return
  if idx=$(rtl_index_for "$dev"); then
    record "$dev" identify PASS "$name is index $idx: $(rtl_list | sed -n "/^ *$idx:/{s/^ *[0-9]*: *//;p}")"
  elif [[ -n "$idx" ]]; then
    record "$dev" identify WARN "no stick named like a $name; assuming generic index $idx (give each stick its own serial: sdrbox rtl-serial)"
  else
    record "$dev" identify FAIL "driver sees no stick for the $name (blacklist applied? rebooted?)"; return
  fi
  local tuner; tuner=$(rx_only rtl_test -d "$idx" -t 2>&1 | sed -n 's/^Found \(.*tuner\).*/\1/p' | head -n1)
  record "$dev" firmware PASS "no firmware; ${tuner:-tuner not reported}"
  [[ $CAPTURE == 1 ]] || return
  local f="$TMP/$dev.cu8" log="$TMP/$dev.log" took n=$((RTL_RATE * SECS))
  timed took rx_only rtl_sdr -d "$idx" -f "$TEST_FREQ_HZ" -s "$RTL_RATE" -n "$n" "$f" >"$log" 2>&1
  judge_capture "$dev" "$f" $((n * 2)) u8 "$log" $? "$took"
}

# ---------------------------------------------------------------- Airspy R2
smoke_airspy() {
  local dev=airspy n=$((AIRSPY_RATE * SECS))
  if [[ $DRY_RUN == 1 ]]; then
    plan "lsusb -d $USB_AIRSPY" "airspy_info" "airspy_rx -r <tmpfile> -f $((TEST_FREQ_HZ / 1000000)) -a $AIRSPY_RATE -t 2 -n $n"
    return
  fi
  if ! usb_present "$USB_AIRSPY"; then record $dev usb FAIL "no Airspy ($USB_AIRSPY) on USB"; return; fi
  record $dev usb PASS "Airspy $USB_AIRSPY present"
  need_tool $dev airspy_info || return
  local f="$TMP/airspy.ci16" log="$TMP/airspy.log" took out fw
  out=$(rx_only airspy_info 2>&1)
  fw=$(sed -n 's/.*Firmware Version[^:]*: *//p' <<<"$out" | head -n1)
  if [[ -z "$fw" ]]; then
    local why; why=$(holder_hint "$USB_AIRSPY")
    record $dev firmware FAIL "airspy_info could not open the device${why:+: $why}"; return
  fi
  if grep -q 'rc10' <<<"$fw"; then record $dev firmware PASS "$fw"
  else record $dev firmware WARN "$fw; current is v1.0.0-rc10-6 (03-update-firmware.sh airspy)"; fi
  [[ $CAPTURE == 1 ]] || return
  timed took rx_only airspy_rx -r "$f" -f "$((TEST_FREQ_HZ / 1000000))" -a "$AIRSPY_RATE" -t 2 -n "$n" >"$log" 2>&1
  judge_capture $dev "$f" $((n * 4)) s16 "$log" $? "$took"
}

# ---------------------------------------------------------------- HackRF One (+ PortaPack Mayhem)
smoke_hackrf() {
  local dev=hackrf n=$((HACKRF_RATE * SECS))
  if [[ $DRY_RUN == 1 ]]; then
    plan "lsusb -d $USB_HACKRF   (and $USB_HACKRF_DFU: recovery mode)" "hackrf_info" \
      "hackrf_transfer -r <tmpfile> -f $TEST_FREQ_HZ -s $HACKRF_RATE -n $n   (receive)"
    return
  fi
  if usb_present "$USB_HACKRF_DFU"; then record $dev usb FAIL "HackRF in DFU recovery mode; see docs/firmware.md"; return; fi
  if ! usb_present "$USB_HACKRF"; then
    record $dev usb FAIL "no HackRF ($USB_HACKRF); with PortaPack: start the HackRF mode app first"; return; fi
  record $dev usb PASS "HackRF $USB_HACKRF present"
  need_tool $dev hackrf_info || return
  local f="$TMP/hackrf.ci8" log="$TMP/hackrf.log" took out fw
  out=$(rx_only hackrf_info 2>&1)
  fw=$(sed -n 's/.*Firmware Version: *//p' <<<"$out" | head -n1)
  if [[ -z "$fw" ]]; then record $dev firmware FAIL "hackrf_info could not open the device"; return; fi
  record $dev firmware PASS "$fw$(grep -q 'Hardware Revision' <<<"$out" && printf ', %s' "$(sed -n 's/.*Hardware Revision: *//p' <<<"$out" | head -n1)")"
  [[ $CAPTURE == 1 ]] || return
  # -r = receive to file. Never -t / -c (transmit); rx_only() refuses them anyway.
  timed took rx_only hackrf_transfer -r "$f" -f "$TEST_FREQ_HZ" -s "$HACKRF_RATE" -n "$n" >"$log" 2>&1
  judge_capture $dev "$f" $((n * 2)) s8 "$log" $? "$took"
}

# ---------------------------------------------------------------- bladeRF Classic and bladeRF 2.0 micro
smoke_bladerf() {
  local dev=bladerf n=$((BLADERF_RATE * SECS))
  local freq=${SDRBOX_TEST_FREQ_HZ:-433920000}  # native range on both generations
  if [[ $DRY_RUN == 1 ]]; then
    plan "lsusb -d $USB_BLADERF1 (or $USB_BLADERF1_OLD, $USB_BLADERF2)" "bladeRF-cli -e version -e info" \
      "Classic only: bladeRF-cli -d '*:serial=<serial>' -e 'print smb_mode'"
    if [[ $CAPTURE == 1 ]]; then
      plan "bladeRF-cli -d '*:serial=<serial>' -e 'set frequency rx $freq; set samplerate rx $BLADERF_RATE; rx config file=<tmpfile> format=bin n=$n; rx start; rx wait'"
    fi
    return
  fi
  local found model="bladeRF 1"
  if ! found=$(bladerf_usb_id); then
    record $dev usb FAIL "$found"
    return
  fi
  HIGH_RATE_IDS[bladerf]=$found
  if [[ $found == "$USB_BLADERF2" ]]; then model="bladeRF 2.0 micro"; fi
  record $dev usb PASS "$model present ($found)"
  need_tool $dev bladeRF-cli || return
  local f="$TMP/bladerf.sc16" log="$TMP/bladerf.log" took out fpga fx3
  local serial size mode rxcmd
  if ! out=$(rx_only bladeRF-cli -e version -e info 2>&1); then
    record $dev firmware FAIL "cannot query $model firmware"
    return
  fi
  fpga=$(grep -i 'FPGA version' <<<"$out" | head -n1 | sed 's/.*: *//')
  fx3=$(grep -i 'Firmware version' <<<"$out" | head -n1 | sed 's/.*: *//')
  if grep -qi 'FPGA.*not loaded\|FPGA version:.*Unknown' <<<"$out" || [[ -z "$fpga" ]]; then
    record $dev firmware FAIL "FPGA not loaded for $model (check the board image in /usr/share/Nuand/bladeRF)"; return
  fi
  serial=$(bladerf_field "serial" <<<"$out")
  size=$(bladerf_field "fpga size" <<<"$out")
  size=${size%% *}
  if [[ ! "$serial" =~ ^[a-fA-F0-9]{8,32}$ || "$serial" =~ ^0+$ ]]; then
    record $dev firmware WARN "cannot confirm a unique bladeRF serial, stopping after identification"
    return
  fi
  if [[ $found == "$USB_BLADERF2" ]]; then
    record $dev firmware PASS "$model, FPGA $fpga, FX3 ${fx3:-?}"
    record $dev xb200 SKIP "XB-200 applies only to bladeRF 1"
  else
    if [[ "$size" != 40 && "$size" != 115 ]]; then
      record $dev firmware WARN "cannot confirm Classic x40 or x115, stopping after identification"
      return
    fi
    record $dev firmware PASS "x$size, FPGA $fpga, FX3 ${fx3:-?}"
    record $dev xb200 SKIP "expansion not probed or enabled, see docs/bladerf.md"
    # J62 shares the clock driver with the XB-200. Never change either.
    mode=""
    if out=$(rx_only bladeRF-cli -d "*:serial=$serial" -e "print smb_mode" 2>&1); then
      mode=$(bladerf_field "smb mode" <<<"$out")
    fi
    case "${mode,,}" in
      disabled) record $dev j62 PASS "SMB mode disabled" ;;
      input|output) record $dev j62 SKIP "J62 $mode active, preserving clock and skipping capture"; return ;;
      unavailable) record $dev j62 SKIP "J62 unavailable, expansion identity unknown, skipping capture"; return ;;
      *) record $dev j62 WARN "cannot read a unique J62 mode, skipping capture"; return ;;
    esac
  fi
  [[ $CAPTURE == 1 ]] || return
  if ! bladerf_native_frequency "$freq" "$found"; then
    record $dev capture SKIP "choose a native frequency for $model"
    return
  fi
  rxcmd="set frequency rx $freq; set samplerate rx $BLADERF_RATE; rx config file=$f format=bin n=$n; rx start; rx wait"
  timed took rx_only bladeRF-cli -d "*:serial=$serial" -e "$rxcmd" >"$log" 2>&1
  judge_capture $dev "$f" $((n * 4)) s16 "$log" $? "$took"
}

# ---------------------------------------------------------------- USB placement
declare -A HIGH_RATE_IDS=([airspy]="$USB_AIRSPY" [hackrf]="$USB_HACKRF")
smoke_usb_layout() {
  local d bus ctrl
  declare -A on_ctrl=() n_ctrl=()
  for d in "${DEVICES[@]}"; do
    [[ -n "${HIGH_RATE_IDS[$d]:-}" ]] || continue
    bus=$(bus_of "${HIGH_RATE_IDS[$d]}"); [[ -n "$bus" ]] || continue
    if ! ctrl=$(controller_of_bus "$bus"); then record usb placement WARN "cannot map bus $bus to a controller"; continue; fi
    on_ctrl[$ctrl]+="$d (bus $bus), "; n_ctrl[$ctrl]=$((${n_ctrl[$ctrl]:-0} + 1))
    if [[ $d == bladerf && "$(bus_speed "$bus")" -lt 5000 ]]; then
      record bladerf usb3 WARN "bladeRF is on a USB 2 bus: move it to a rear USB 3 port"
    elif [[ $d == bladerf ]]; then record bladerf usb3 PASS "on a USB 3 bus ($bus)"; fi
  done
  for ctrl in "${!on_ctrl[@]}"; do
    local list=${on_ctrl[$ctrl]%, }
    if [[ ${n_ctrl[$ctrl]} -ge 2 ]]; then
      record usb placement WARN "controller $ctrl shared by $list: streaming all at once may drop samples"
    else
      record usb placement PASS "controller $ctrl: $list"
    fi
  done
}

# ---------------------------------------------------------------- sdrbox
smoke_soapy() {
  local device driver seen=" " found="" warnings=""
  if [[ $DRY_RUN != 1 ]] && ! have SoapySDRUtil; then
    record soapy tool WARN "SoapySDRUtil not installed"
    return
  fi
  for device in "${DEVICES[@]}"; do
    driver=${device/nesdr/rtlsdr}
    [[ "$seen" == *" $driver "* ]] && continue
    seen+="$driver "
    if [[ $DRY_RUN == 1 ]]; then
      echo "  would run: SoapySDRUtil --find=driver=$driver"
    else
      # Drain the entire output and keep just a match for this local driver.
      if rx_only SoapySDRUtil "--find=driver=$driver" 2>/dev/null |
        awk -v driver="$driver" '$1=="driver" && $2=="=" && $3==driver {ok=1} END {exit !ok}'; then
        found+=" $driver"
      else
        warnings+=" $driver"
      fi
    fi
  done
  if [[ $DRY_RUN == 1 ]]; then return; fi
  if [[ -n "$warnings" ]]; then
    record soapy find WARN "drivers seen:$found; missing or failed:$warnings"
  else
    record soapy find PASS "drivers seen:$found"
  fi
}

smoke_sdrbox() {
  if ! have sdrbox; then record sdrbox installed SKIP "sdrbox not on PATH"; return; fi
  if [[ $DRY_RUN == 1 ]]; then echo "  would run: sdrbox devices; sdrbox check"; return; fi
  local out
  if out=$(sdrbox devices 2>&1); then record sdrbox devices PASS "$(($(wc -l <<<"$out") - 1)) device(s) listed"
  else record sdrbox devices FAIL "$(tail -n1 <<<"$out")"; fi
  if out=$(sdrbox check 2>&1); then record sdrbox check PASS "$(tail -n1 <<<"$out")"
  else record sdrbox check WARN "$(tail -n1 <<<"$out") (run the first-boot wizard: sdrbox setup)"; fi
}

# ---------------------------------------------------------------- report
write_report() {
  local dir=$1 stamp file i f n_pass=0 n_warn=0 n_fail=0
  mkdir -p "$dir" 2>/dev/null
  if [[ ! -w "$dir" ]]; then dir="$HOME/.local/state/sdr-box"; mkdir -p "$dir"; fi
  stamp=$(date -u +%Y%m%dT%H%M%SZ); file="$dir/smoke-$stamp.json"
  printf '\n%-9s %-10s %-5s %s\n' DEVICE CHECK RESULT DETAIL
  for i in "${RESULTS[@]}"; do
    IFS=$'\t' read -r -a f <<<"$i"
    printf '%-9s %-10s %-5s %s\n' "${f[0]}" "${f[1]}" "${f[2]}" "${f[3]}"
    case "${f[2]}" in PASS) n_pass=$((n_pass + 1)) ;; FAIL) n_fail=$((n_fail + 1)) ;; *) n_warn=$((n_warn + 1)) ;; esac
  done
  {
    printf '{\n  "tool": "05-smoke-test.sh",\n  "time": %s,\n  "host": %s,\n' "$(json_str "$(date -Is)")" "$(json_str "$(hostname)")"
    printf '  "devices": [%s],\n' "$(for d in "${DEVICES[@]}"; do printf '%s,' "$(json_str "$d")"; done | sed 's/,$//')"
    printf '  "capture_seconds": %s,\n  "transmit": false,\n' "$SECS"
    printf '  "summary": {"pass": %d, "warn": %d, "fail": %d},\n  "results": [\n' "$n_pass" "$n_warn" "$n_fail"
    local sep=""
    for i in "${RESULTS[@]}"; do
      IFS=$'\t' read -r -a f <<<"$i"
      printf '%s    {"device": %s, "check": %s, "status": %s, "detail": %s}' "$sep" \
        "$(json_str "${f[0]}")" "$(json_str "${f[1]}")" "$(json_str "${f[2]}")" "$(json_str "${f[3]:-}")"
      sep=$',\n'
    done
    printf '\n  ]\n}\n'
  } > "$file"
  ln -sf "$(basename "$file")" "$dir/smoke-latest.json"
  echo
  info "Report: $file  (PASS $n_pass, WARN $n_warn, FAIL $n_fail)"
  [[ $n_fail -eq 0 ]]
}

# ---------------------------------------------------------------- main
main() {
  local list="" a d
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --devices) list="${2:?}"; shift ;;
      --devices=*) list="${1#*=}" ;;
      --secs) SECS="${2:?}"; shift ;;
      --report-dir) REPORT_DIR="${2:?}"; shift ;;
      --no-capture) CAPTURE=0 ;;
      --no-sdrbox) RUN_SDRBOX=0 ;;
      --dry-run) DRY_RUN=1 ;;
      -h|--help) sed -n '2,/^set -uo/{/^set -uo/d;s/^# \{0,1\}//;p}' "${BASH_SOURCE[0]}"; return 0 ;;
      *) die "Unknown option: $1 (see --help)" ;;
    esac
    shift
  done
  [[ "$SECS" =~ ^[1-9][0-9]*$ ]] || die "--secs must be a positive whole number"
  if [[ -n "$list" ]]; then
    IFS=',' read -r -a DEVICES <<<"$list"
    for d in "${DEVICES[@]}"; do
      [[ " ${ALL_DEVICES[*]} " == *" $d "* ]] || die "Unknown device $d (choose from: ${ALL_DEVICES[*]})"
    done
  else
    DEVICES=("${ALL_DEVICES[@]}")
  fi

  TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
  if [[ $DRY_RUN == 1 ]]; then
    info "Dry run: the plan for ${DEVICES[*]} (receive only, ${SECS}s per requested capture)"
  else
    info "Smoke test: ${DEVICES[*]} (receive only, nothing transmits)"
  fi
  for d in "${DEVICES[@]}"; do
    info "$d"
    case "$d" in
      rtlsdr|nesdr) smoke_rtl "$d" ;;
      *) "smoke_$d" ;;
    esac
  done
  info "USB placement"
  if [[ $DRY_RUN == 1 ]]; then echo "  would read: lsusb -d <id>, $SYSFS/bus/usb/devices/usb<N>"
  else smoke_usb_layout; fi
  info "SoapySDR"
  smoke_soapy
  if [[ $RUN_SDRBOX == 1 ]]; then info "sdrbox"; smoke_sdrbox; fi
  if [[ $DRY_RUN == 1 ]]; then info "Dry run: nothing was run; a report would go to $REPORT_DIR"; return 0; fi
  write_report "$REPORT_DIR"
}

# Tests source this file with SMOKE_SOURCE_ONLY=1 to reach the functions.
if [[ "${SMOKE_SOURCE_ONLY:-0}" != 1 ]]; then main "$@"; fi
