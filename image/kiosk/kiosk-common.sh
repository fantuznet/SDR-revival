# Shared by sdr-kiosk and sdr-kiosk-setup (sourced, not run).
# Settings are key=value lines; each value is checked against a pattern, so
# nothing from the SD card's boot partition is ever run as shell code.
# shellcheck shell=bash

KIOSK_CONF="${SDR_KIOSK_CONF:-/etc/sdr-box/kiosk.conf}"
# The distribution's Python, which python3-gi belongs to.
# shellcheck disable=SC2034  # used by sdr-kiosk
KIOSK_PYTHON="${SDR_KIOSK_PYTHON:-/usr/bin/python3}"
KIOSK_KEYS=(kiosk panel rotate touch_params spi_overlay video_mode url token_file
            mode idle slide_seconds slides control dim cursor browser)

declare -gA KIOSK_PATTERN=(
  [kiosk]='^(on|off|auto)$'
  [panel]='^(auto|dsi7|dsi7-v2|dsi5-v2|hdmi|spi)$'
  [rotate]='^(0|90|180|270)$'
  [touch_params]='^([a-z_]+(=[0-9]+)?(,[a-z_]+(=[0-9]+)?)*)?$'
  [spi_overlay]='^([a-z0-9][a-z0-9_-]*(,[a-z0-9_]+(=[A-Za-z0-9_.-]+)?)*)?$'
  [video_mode]='^([0-9]{3,4}x[0-9]{3,4}(@[0-9]{2,3})?)?$'
  [url]='^https?://[][A-Za-z0-9.:_-]+(/[A-Za-z0-9._~/%-]*)?$'
  [token_file]='^(/[A-Za-z0-9._/-]+)?$'
  [mode]='^(ui|screensaver|ui-only)$'
  [idle]='^[0-9]{1,5}$'
  [slide_seconds]='^[0-9]{1,3}$'
  [slides]='^[a-z]+(,[a-z]+)*$'
  [control]='^(0|1)$'
  [dim]='^([0-9]{1,2}-[0-9]{1,2})?$'
  [cursor]='^(0|1)$'
  [browser]='^(auto|webkit|chromium|cog)$'
)

declare -gA KIOSK_DEFAULT=(
  [kiosk]=auto [panel]=auto [rotate]=0 [touch_params]="" [spi_overlay]="" [video_mode]=""
  [url]="http://127.0.0.1:8080/kiosk" [token_file]=/etc/sdrbox/token
  [mode]=ui [idle]=120 [slide_seconds]=12 [slides]="overview,decodes,map,waterfall,activity,system"
  [control]=1 [dim]="" [cursor]=0 [browser]=auto
)

# shellcheck disable=SC2034  # used by the scripts that source this file
declare -gA K=()

kiosk_log() { printf 'sdr-kiosk: %s\n' "$*" >&2; }

# kiosk_read FILE: take the valid key=value lines of FILE into K (later wins).
kiosk_read() {
  local file=$1 line key value
  [[ -r "$file" ]] || return 0
  while IFS= read -r line || [[ -n "$line" ]]; do
    line=${line%$'\r'}
    [[ "$line" =~ ^[[:space:]]*([a-z_]+)[[:space:]]*=[[:space:]]*(.*[^[:space:]])?[[:space:]]*$ ]] || continue
    key=${BASH_REMATCH[1]}; value=${BASH_REMATCH[2]:-}
    if [[ -z "${KIOSK_PATTERN[$key]+x}" ]]; then
      kiosk_log "$file: unknown setting $key (ignored)"
    elif [[ "$value" =~ ${KIOSK_PATTERN[$key]} ]]; then
      K[$key]=$value
    else
      kiosk_log "$file: bad value for $key: $value (ignored)"
    fi
  done < "$file"
}

# kiosk_load: defaults, then the settings file.
kiosk_load() {
  local k
  # shellcheck disable=SC2034
  for k in "${KIOSK_KEYS[@]}"; do K[$k]=${KIOSK_DEFAULT[$k]}; done
  kiosk_read "$KIOSK_CONF"
}
