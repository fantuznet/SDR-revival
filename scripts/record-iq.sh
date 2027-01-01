#!/usr/bin/env bash
# Record raw IQ from any SDR in the box into a SigMF pair
# (.sigmf-data + .sigmf-meta) that SatDump, Inspectrum, GNU Radio,
# Python (sigmf, numpy) and SDR++ can open later.
#
# Usage: sdr-record <device> <frequency> <sample-rate> <seconds> [gain] [label] [bias]
#   device       rtlsdr | rtlsdr:<serial> | airspy | hackrf | bladerf
#   frequency    Hz, or with suffix: 1090M, 137.9M, 7.074M, 2.4G
#   sample-rate  S/s, or with suffix: 2.4M, 10M, 20M
#   seconds      length of the recording
#   gain         device gain in dB, on an Airspy a step from 0 to 21, on a HackRF
#                the LNA (default: a middle value per device, a HackRF's LNA 40, VGA 28)
#   label        short free text stored in the file name and metadata
#   bias         the word bias: power the antenna port (bias tee) for an LNA or
#                active antenna. Off otherwise (airspy_rx switches it off).
#                Never on a DC-shorted antenna. docs/bias-tee.md
#
# Examples:
#   sdr-record rtlsdr:00000001 1090M 2.4M 60 40 adsb-test
#   sdr-record airspy 137.9M 2.5M 900 15 meteor-pass
#   sdr-record hackrf 433.92M 2M 30 "" ism
#
# A gap in the samples does not show in the file. So the growing file is compared
# with the clock: what is missing goes into the metadata (sdrbox:lost_s, in
# seconds) and onto the screen. docs/monitoring.md#lost-samples
#
# Receive only. Output goes to $SDR_DATA/iq/<date>/ and is removed after
# IQ_RETENTION_DAYS (see /etc/sdr-box.conf); move keepers to $SDR_DATA/projects.
set -euo pipefail
self="$(readlink -f "$0")"
cd "$(dirname "$self")" || exit 1
# shellcheck source=lib.sh
source ./lib.sh
CONF="${SDRBOX_CONF:-/etc/sdr-box.conf}"
load_sdr_box_conf "$CONF"
# Not $HOME: under sudo that is /root, out of sight of sdrbox and retention.
SDR_DATA="${SDR_DATA:-$SDR_DATA_DEFAULT}"; MIN_FREE_GB="${MIN_FREE_GB:-20}"

[[ $# -ge 4 ]] || { sed -n '2,/^set /{/^#/p}' "$self"; exit 1; }
dev="$1"; label="${6:-}"; bias=0; [[ "${7:-}" == bias ]] && bias=1

num() { # "137.9M" -> 137900000
  awk -v v="$1" 'BEGIN{ m=1; u=toupper(substr(v,length(v)));
    if(u=="K"){m=1e3} else if(u=="M"){m=1e6} else if(u=="G"){m=1e9}
    if(m>1){v=substr(v,1,length(v)-1)} printf "%.0f", v*m }'
}
freq=$(num "$2"); rate=$(num "$3"); secs="$4"; gain="${5:-}"
samples=$((rate * secs))
serial=""; [[ "$dev" == *:* ]] && { serial="${dev#*:}"; dev="${dev%%:*}"; }

case "$dev" in
  rtlsdr)  dtype=cu8;    bps=2; gain="${gain:-30}"; hw="RTL-SDR (RTL2832U)"
           # rtl_sdr counts the bytes in 32 bits and starts again at 0 behind that.
           (( samples < 1 << 31 )) || die "rtl_sdr records $(((1 << 31) / rate)) s at this rate at most"
           # rtl_sdr has no bias flag: sdrbox switches it before the job starts;
           # by hand, rtl_biast -b 1 (RTL-SDR Blog V3/V4 only).
           (( bias == 0 )) || warn "rtl_sdr leaves the bias tee as it is (sdrbox or rtl_biast set it)" ;;
  hackrf)  dtype=ci8;    bps=2; hw="HackRF One (PortaPack, Mayhem HackRF mode)"
           # A gain is the LNA. Without one, as everywhere in the box: LNA 40, VGA 28,
           # and VGA 16 on the FM band (docs/gain.md).
           vga=20
           [[ -n "$gain" ]] || { gain=40; vga=28; (( freq < 76000000 || freq > 108000000 )) || vga=16; } ;;
  airspy)  dtype=ci16_le; bps=4; gain="${gain:-15}"; hw="Airspy R2"
           [[ $rate == 10000000 || $rate == 2500000 ]] || die "Airspy R2 records at 10M or 2.5M only" ;;
  bladerf) dtype=ci16_le; bps=4; gain="${gain:-30}"; hw="bladeRF x115 (SC16Q11)"
           (( bias == 0 )) || die "The bladeRF x115 has no bias tee: use an external one" ;;
  *) die "Unknown device '$dev' (rtlsdr, airspy, hackrf, bladerf)" ;;
esac

shown="$gain dB"; [[ "$dev" == airspy ]] && shown="step $gain"
[[ "$dev" == hackrf ]] && shown="LNA $gain dB, VGA $vga dB"
bytes=$((samples * bps))
day="$SDR_DATA/iq/$(date -u +%Y-%m-%d)"; mkdir -p "$day"
free_gb=$(df -P --block-size=1G "$day" | awk 'NR==2{print $4}')
need_gb=$(( bytes / 1000000000 + 1 ))
(( free_gb - need_gb >= MIN_FREE_GB )) || die "Needs ${need_gb} GB; only ${free_gb} GB free (keeping ${MIN_FREE_GB} GB spare)"

stamp=$(date -u +%Y%m%dT%H%M%SZ)
base="$day/${stamp}_${dev}_$(awk -v f="$freq" 'BEGIN{printf "%.4fMHz", f/1e6}')${label:+_${label//\//-}}"
data="$base.sigmf-data"; meta="$base.sigmf-meta"

blade() { bladeRF-cli ${serial:+-d "*:serial=$serial"} -e "$1" "${@:2}"; }

# A bladeRF 1 (x40, x115) adds a constant about ten times its noise at the
# frequency it is tuned to. `cal dc rx` sets the radio's own correction, for this
# frequency and gain. It has a run of its own, because an error ends the commands
# after it. Receive only: `cal lms`, `cal dc tx` and `cal dc rxtx` would transmit.
note=""
remove_dc_offset() {
  local out
  out=$(blade info 2>&1) || return 0
  grep -Eq 'FPGA size:[[:space:]]*(40|115) KLE' <<<"$out" || return 0  # a bladeRF 2.0 does it alone
  if out=$(blade "$tuned; cal dc rx" 2>&1) && [[ $out == *"RX DC I: Value"*"RX DC Q: Value"* ]]; then
    note=", DC offset removed"
    ok "DC offset removed at this frequency and gain"
  else
    warn "The DC offset stays at the centre of this recording: $(tail -n 1 <<<"$out")"
  fi
}

# None of the four programs reports a gap. They write as many samples as they were
# asked for, so a loss only makes them take longer:
#   rtl_sdr          says nothing
#   airspy_rx        says nothing, although libairspy counts the buffers it drops
#   hackrf_transfer  with -B: how often the HackRF's own buffer ran over
#   bladeRF-cli      "RX overrun" for each, but only with -v debug
# This reads what they print, passes it on without those two extras (sdrbox would
# count each line with "overrun" in it), and watches the file until they end. The
# time between the radio and the file goes up and down, but its shortest value of
# some seconds rises for good only when samples are missing. sdrdsp measures its
# own streams in the same way (sdrdsp/streamloss.py).
read -r -d '' WATCH <<'PY' || true
import os, re, select, signal, sys, time

data, per_sample, rate, asked = sys.argv[1], *map(float, sys.argv[2:])
BLOCK = 131072  # samples that arrive in the file at once, at most
LEAST = max(0.05, 2 * BLOCK / rate)  # seconds: a smaller step is no sure loss
CRYSTAL = 200e-6  # no radio's clock is further off
WINDOW = min(5.0, asked / 4)
LAST = max(min(1.0, WINDOW / 2), 3 * BLOCK / rate)  # seconds that tell for the end
LINE = 4096  # bytes: a longer line is passed on in pieces
STATS = re.compile(rb", -?\d+ bytes \w+ in buffer, (\d+) overruns, longest \d+ bytes")
# At the end the HackRF runs over once more, because nobody reads it any longer.
AFTER = re.compile(rb"Transfer statistics:|\d+ bytes transferred by M\d|\d+ overruns, longest")

overruns = size = 0
start = until = first = base = None
low, lost, recent, no_stats = float("inf"), 0.0, [], False


def step(late):
    """The shortest delay is now `late`: more than before is lost, less was only late."""
    global lost
    if abs(late - base) > LEAST:
        lost = max(0.0, lost + late - base)


def look():
    global size, start, until, first, base, low, recent
    try:
        now_size = os.stat(data).st_size
    except OSError:
        return
    if now_size == size:
        return
    size, now = now_size, time.monotonic()
    late = now - size / per_sample / rate
    if start is None:
        start, until = now, now + WINDOW
    low = min(low, late)
    recent = [r for r in recent if r[0] > now - LAST] + [(now, late)]
    if now >= until:
        if base is None:
            first = low
        else:
            step(low)
        base, low, until = low, float("inf"), now + WINDOW


def shown(line):
    global overruns, no_stats
    if line.startswith(b"[DEBUG"):  # libbladeRF
        overruns += b"RX overrun" in line
        return b""
    if m := STATS.search(line):
        overruns = int(m[1])
        return line[: m.start()] + line[m.end() :]
    if line.startswith(b"hackrf_get_m0_state() failed"):  # old firmware: once is enough
        no_stats, before = True, no_stats
        return b"" if before else line
    return b"" if AFTER.match(line) else line


# It ends with the program, when nobody is left to write to its input.
signal.signal(signal.SIGINT, signal.SIG_IGN)
signal.signal(signal.SIGTERM, signal.SIG_IGN)
rest = b""
while True:
    ready = select.select([0], [], [], 0.02)[0]
    look()
    if not ready:
        continue
    chunk = os.read(0, 65536)
    *lines, rest = (rest + chunk).splitlines(True) or [b""]
    if rest.endswith(b"\n") or len(rest) > LINE or not chunk:
        lines, rest = [*lines, rest], b""
    try:
        os.write(2, b"".join(map(shown, lines)))
    except OSError:
        pass  # nobody reads it: the recording goes on
    if not chunk:
        break
if base is not None:
    late, seconds = min(r[1] for r in recent), recent[-1][0] - start
    step(late)
    # Many small gaps, each below LEAST, add up too.
    if late - first > LEAST + CRYSTAL * seconds:
        lost = max(lost, late - first - CRYSTAL * seconds)
print(f"{lost:.2f} {overruns}")
PY

info "Recording $dev at $(awk -v f="$freq" 'BEGIN{print f/1e6}') MHz, $rate S/s, ${secs}s, gain $shown"
info "About $(awk -v b="$bytes" 'BEGIN{printf "%.0f", b/1e6}') MB to $data"

if [[ "$dev" == bladerf ]]; then
  tuned="set frequency rx $freq; set samplerate rx $rate; set gain rx $gain"
  remove_dc_offset
fi

lost_s=0 overruns=0
iso=$(date -u +%Y-%m-%dT%H:%M:%SZ)
describe() {
  python3 -I - "$meta" "$dtype" "$rate" "$freq" "$iso" "$hw" "$shown" "$label" "$dev" "$serial" "$note" "$lost_s" "$overruns" <<'PY'
import json, os, sys
meta, dtype, rate, freq, iso, hw, gain, label, dev, serial, note, lost_s, overruns = sys.argv[1:]
doc = {
  "global": {
    "core:datatype": dtype,
    "core:sample_rate": float(rate),
    "core:version": "1.2.0",
    "core:hw": hw + (f" serial {serial}" if serial else ""),
    "core:recorder": "sdr-box record-iq.sh",
    "core:description": f"{label or dev + ' capture'} (gain {gain}{note})",
  },
  "captures": [{"core:sample_start": 0, "core:frequency": float(freq), "core:datetime": iso}],
  "annotations": [],
}
# As `sdrdsp record` writes it, and only when something was lost.
lost = {"sdrbox:overflows": int(overruns), "sdrbox:lost_s": float(lost_s)}
if lost := {k: v for k, v in lost.items() if v}:
    extension = {"name": "sdrbox", "version": "1.0.0", "optional": True}
    doc["global"] |= {**lost, "core:extensions": [extension]}
with open(meta + ".new", "w") as f:
    json.dump(doc, f, indent=2)
os.replace(meta + ".new", meta)
PY
}

# The description comes first: a recording that is stopped early, at the end of a
# satellite pass for example, must not lose it. What was lost is added at the end,
# then too. Without samples the description goes again.
finish() {
  trap - EXIT
  # The last words of the program, and what the watcher found. A signal can end the
  # recording with its stderr still in place: then the watcher would never see an end.
  exec {told}>&- 2>&"$stderr"
  wait "$watch" || true
  [[ ! -s "$found" ]] || read -r lost_s overruns < "$found"
  rm -f -- "$found"
  if [[ ! -s "$data" ]]; then
    rm -f -- "$meta"
  elif [[ "$overruns" != 0 || "$lost_s" != 0.00 ]]; then
    describe
  fi
}
describe
found=$(mktemp)
exec {stderr}>&2
exec {told}> >(exec python3 -I -c "$WATCH" "$data" "$bps" "$rate" "$secs" > "$found")
watch=$!
trap finish EXIT
# Killed without these, bash can no longer wait for anything in finish(). Ctrl-C ends
# the program, which writes the rest of its samples; then it goes on here.
trap 'exit 143' TERM; trap 'exit 129' HUP; trap : INT
code=0
case "$dev" in
  # rtl_sdr never stops when the last sample fills one of its buffers.
  rtlsdr)  rtl_sdr ${serial:+-d "$serial"} -f "$freq" -s "$rate" -g "$gain" \
             -n "$((samples % 131072 ? samples : samples - 1))" "$data" ;;
  hackrf)  stats=(); [[ "$(hackrf_transfer -h 2>&1)" != *"[-B]"* ]] || stats=(-B)
           hackrf_transfer ${serial:+-d "$serial"} -r "$data" -f "$freq" -s "$rate" -n "$samples" -l "$gain" -g "$vga" \
             -p "$bias" "${stats[@]}" ;;
  # airspy_rx takes a serial number without 0x for a decimal one and refuses it.
  airspy)  airspy_rx ${serial:+-s "0x${serial#0x}"} -r "$data" -f "$(awk -v f="$freq" 'BEGIN{printf "%.6f", f/1e6}')" \
             -a "$rate" -t 2 -g "$gain" -n "$samples" -b "$bias" ;;
  bladerf) blade "$tuned; rx config file=$data format=bin n=$samples; rx start; rx wait" -v debug ;;
esac 2>&"$told" || code=$?
finish
(( code == 0 )) || exit "$code"

got=$(stat -c %s "$data" 2>/dev/null || echo 0)
# From a tenth of a second on, a loss is worth a warning. That is about the shortest
# message people record for: a frame of a Meteor weather satellite takes 0.11 s, a
# packet longer. So a gap of that length can have swallowed a whole one. It is not a
# share of the recording, because a gap costs the same message in a long one as in a
# short one. It is also about the least that the clock can tell for sure. What is
# shorter stands in the metadata only.
LOSS_S=0.1
matters() { awk -v s="$1" -v least="$LOSS_S" 'BEGIN{exit !(s >= least)}'; }
short_s=$(awk -v b="$((bytes - got))" -v r="$((rate * bps))" 'BEGIN{printf "%.2f", b/r}')
often=""; (( overruns == 0 )) || often=" The program reported $overruns overrun(s)."
if matters "$lost_s"; then
  warn "Samples lost: about $lost_s s of signal are missing in this recording.$often A lower sample rate or another USB port helps."
elif (( overruns > 0 )); then
  info "Samples lost, less than $LOSS_S s together.$often"
fi
if matters "$short_s"; then
  warn "The recording ended $short_s s early: got $got of $bytes bytes."
else
  ok "Saved $(awk -v b="$got" 'BEGIN{printf "%.0f", b/1e6}') MB"
fi
echo "  $data"
echo "  $meta"
printf '%s\trecord\t%s\t%s\t%s\t%s\n' "$(date -Is)" "$dev" "$freq" "$rate" "$data" \
  >> "${SDRBOX_LOG_DIR}/recordings.log" 2>/dev/null || true
