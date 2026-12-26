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
#   gain         device gain in dB, on an Airspy a step from 0 to 21
#                (default: a middle value per device)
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
           # rtl_sdr has no bias flag: sdrbox switches it before the job starts;
           # by hand, rtl_biast -b 1 (RTL-SDR Blog V3/V4 only).
           (( bias == 0 )) || warn "rtl_sdr leaves the bias tee as it is (sdrbox or rtl_biast set it)" ;;
  hackrf)  dtype=ci8;    bps=2; gain="${gain:-16}"; hw="HackRF One (PortaPack, Mayhem HackRF mode)" ;;
  airspy)  dtype=ci16_le; bps=4; gain="${gain:-15}"; hw="Airspy R2"
           [[ $rate == 10000000 || $rate == 2500000 ]] || die "Airspy R2 records at 10M or 2.5M only" ;;
  bladerf) dtype=ci16_le; bps=4; gain="${gain:-30}"; hw="bladeRF x115 (SC16Q11)"
           (( bias == 0 )) || die "The bladeRF x115 has no bias tee: use an external one" ;;
  *) die "Unknown device '$dev' (rtlsdr, airspy, hackrf, bladerf)" ;;
esac

shown="$gain dB"; [[ "$dev" == airspy ]] && shown="step $gain"
bytes=$((samples * bps))
day="$SDR_DATA/iq/$(date -u +%Y-%m-%d)"; mkdir -p "$day"
free_gb=$(df -P --block-size=1G "$day" | awk 'NR==2{print $4}')
need_gb=$(( bytes / 1000000000 + 1 ))
(( free_gb - need_gb >= MIN_FREE_GB )) || die "Needs ${need_gb} GB; only ${free_gb} GB free (keeping ${MIN_FREE_GB} GB spare)"

stamp=$(date -u +%Y%m%dT%H%M%SZ)
base="$day/${stamp}_${dev}_$(awk -v f="$freq" 'BEGIN{printf "%.4fMHz", f/1e6}')${label:+_$label}"
data="$base.sigmf-data"; meta="$base.sigmf-meta"

blade() { bladeRF-cli ${serial:+-d "*:serial=$serial"} -e "$1"; }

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

info "Recording $dev at $(awk -v f="$freq" 'BEGIN{print f/1e6}') MHz, $rate S/s, ${secs}s, gain $shown"
info "About $(awk -v b="$bytes" 'BEGIN{printf "%.0f", b/1e6}') MB to $data"

if [[ "$dev" == bladerf ]]; then
  tuned="set frequency rx $freq; set samplerate rx $rate; set gain rx $gain"
  remove_dc_offset
fi

# The description comes first: a recording that is stopped early, at the end of a
# satellite pass for example, must not lose it. Without samples it goes again.
trap '[[ -s "$data" ]] || rm -f -- "$meta"' EXIT
iso=$(date -u +%Y-%m-%dT%H:%M:%SZ)
python3 -I - "$meta" "$dtype" "$rate" "$freq" "$iso" "$hw" "$shown" "$label" "$dev" "$serial" "$note" <<'PY'
import json, sys
meta, dtype, rate, freq, iso, hw, gain, label, dev, serial, note = sys.argv[1:]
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
with open(meta, "w") as f:
    json.dump(doc, f, indent=2)
PY

case "$dev" in
  rtlsdr)  rtl_sdr ${serial:+-d "$serial"} -f "$freq" -s "$rate" -g "$gain" -n "$samples" "$data" ;;
  hackrf)  hackrf_transfer ${serial:+-d "$serial"} -r "$data" -f "$freq" -s "$rate" -n "$samples" -l "$gain" -g 20 \
             -p "$bias" ;;
  # airspy_rx takes a serial number without 0x for a decimal one and refuses it.
  airspy)  airspy_rx ${serial:+-s "0x${serial#0x}"} -r "$data" -f "$(awk -v f="$freq" 'BEGIN{printf "%.6f", f/1e6}')" \
             -a "$rate" -t 2 -g "$gain" -n "$samples" -b "$bias" ;;
  bladerf) blade "$tuned; rx config file=$data format=bin n=$samples; rx start; rx wait" ;;
esac

got=$(stat -c %s "$data" 2>/dev/null || echo 0)
if (( got < bytes * 95 / 100 )); then
  warn "Got $got of $bytes bytes: the device stopped early or dropped samples."
else
  ok "Saved $(awk -v b="$got" 'BEGIN{printf "%.0f", b/1e6}') MB"
fi
echo "  $data"
echo "  $meta"
printf '%s\trecord\t%s\t%s\t%s\t%s\n' "$(date -Is)" "$dev" "$freq" "$rate" "$data" \
  >> "${SDRBOX_LOG_DIR}/recordings.log" 2>/dev/null || true
