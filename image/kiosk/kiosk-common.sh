# Shared by sdr-kiosk and sdr-kiosk-setup (sourced, not run).
# Settings are key=value lines; each value is checked against a pattern, so
# nothing from the SD card's boot partition is ever run as shell code.
# shellcheck shell=bash

KIOSK_CONF="${SDR_KIOSK_CONF:-/etc/sdr-box/kiosk.conf}"
# The distribution's Python, which python3-gi belongs to.
# shellcheck disable=SC2034  # used by sdr-kiosk
KIOSK_PYTHON="${SDR_KIOSK_PYTHON:-/usr/bin/python3}"
KIOSK_KEYS=(kiosk panel rotate touch_params spi_overlay overlays video_mode output touch_matrix
            url token_file tls_ca_file mode idle slide_seconds slides control dim cursor browser)
KIOSK_PANELS="${SDR_KIOSK_PANELS:-$(dirname "${BASH_SOURCE[0]}")/panels.txt}"
# One overlay with its options, as config.txt takes it after dtoverlay=.
OVERLAY_RE='[a-z0-9][a-z0-9_-]*(,[a-z0-9_.-]+(=[A-Za-z0-9_.-]+)?)*'

declare -gA KIOSK_PATTERN=(
  [kiosk]='^(on|off|auto)$'
  [panel]='^[a-z0-9][a-z0-9.-]{0,40}$'
  [rotate]='^(0|90|180|270)$'
  [touch_params]='^([a-z0-9_-]+(=[0-9]+)?(,[a-z0-9_-]+(=[0-9]+)?)*)?$'
  [spi_overlay]="^($OVERLAY_RE)?\$"
  [overlays]="^($OVERLAY_RE(;$OVERLAY_RE)*)?\$"
  [video_mode]='^([0-9]{3,4}x[0-9]{3,4}(@[0-9]{2,3})?)?$'
  [output]='^(auto|[A-Z]+(-[A-Z0-9]+)*)$'
  [touch_matrix]='^(-?[0-9]+(\.[0-9]+)?( -?[0-9]+(\.[0-9]+)?){5})?$'
  [url]='^https?://[][A-Za-z0-9.:_-]+(/[A-Za-z0-9._~/%-]*)?$'
  [token_file]='^(/[A-Za-z0-9._/-]+)?$'
  [tls_ca_file]='^(/[A-Za-z0-9._/-]+)?$'
  [mode]='^(ui|screensaver|ui-only|wall)$'
  [idle]='^[0-9]{1,5}$'
  [slide_seconds]='^[0-9]{1,3}$'
  [slides]='^[a-z]+(,[a-z]+)*$'
  [control]='^(0|1)$'
  [dim]='^([0-9]{1,2}-[0-9]{1,2})?$'
  [cursor]='^(0|1)$'
  [browser]='^(auto|webkit|chromium|cog)$'
)

declare -gA KIOSK_DEFAULT=(
  [kiosk]=auto [panel]=auto [rotate]=0 [touch_params]="" [spi_overlay]="" [overlays]=""
  [video_mode]="" [output]=auto [touch_matrix]=""
  [url]="https://127.0.0.1:8080/kiosk" [token_file]=/etc/sdrbox/token
  [tls_ca_file]=/etc/sdrbox/tls/server.crt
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

trim() { local s=$1; s="${s#"${s%%[![:space:]]*}"}"; printf '%s' "${s%"${s##*[![:space:]]}"}"; }

# kiosk_panel NAME: the panel's catalogue entry into P_KIND, P_LINES (one
# config.txt line each), P_MODE and P_DESC; returns 1 for an unknown name.
kiosk_panel() {
  local name=$1 n kind lines mode desc l
  P_KIND=""; P_LINES=(); P_MODE=""; P_DESC=""
  [[ -r "$KIOSK_PANELS" ]] || return 1
  while IFS='|' read -r n kind lines mode desc; do
    n=$(trim "$n"); [[ -z "$n" || "$n" == \#* ]] && continue
    [[ "$n" == "$name" ]] || continue
    # (read by the scripts that source this file)
    # shellcheck disable=SC2034
    P_KIND=$(trim "$kind")
    # shellcheck disable=SC2034
    P_MODE=$(trim "$mode")
    # shellcheck disable=SC2034
    P_DESC=$(trim "$desc")
    while IFS= read -r l; do
      l=$(trim "$l"); [[ -n "$l" ]] && P_LINES+=("$l")
    done < <(echo "$lines" | sed 's/ ; /\n/g')
    return 0
  done < "$KIOSK_PANELS"
  return 1
}

# kiosk_panel_names: every name in the catalogue, with what it is.
kiosk_panel_names() {
  local n kind lines mode desc
  while IFS='|' read -r n kind lines mode desc; do
    n=$(trim "$n"); [[ -z "$n" || "$n" == \#* ]] && continue
    printf '%-22s %-7s %s\n' "$n" "$(trim "$kind")" "$(trim "$desc")"
  done < "$KIOSK_PANELS"
}
