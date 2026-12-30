#!/usr/bin/env bash
# The optional pieces of the SDR box, from the one shared table
# sdrbox/src/sdrbox/components.txt: every platform installs from it, so the
# PC, the live USB images and the Raspberry Pi images offer the same things.
# `sdrbox extras` on a running box is the friendly front end to this script.
#
# Usage: scripts/components.sh list [pc|live|pi]
#        scripts/components.sh status [pc|live|pi]       installed / update / missing, exit 1 if a default one is missing
#        sudo scripts/components.sh install [--dry-run] ID...
#        sudo scripts/components.sh install-defaults [--dry-run] [--skip ID,ID] [--rebuild|--no-rebuild] pc|live|pi
#
# install-defaults adds every component marked `base` for the platform that
# is not installed yet (the first program in its `proves` column is the
# test), so it is safe to re-run and cheap after a full install. A component
# with a decoder built from source that is older than this release wants
# (decoder-pins.txt) is built again, except on a Pi, which needs much longer
# than a PC: there it is only named, unless --rebuild asks for it.
# --no-rebuild leaves it on the others too. Each piece is best effort: one
# that fails is reported and the rest still install; the exit status is 1 if
# any failed.
set -euo pipefail
REPO="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
# shellcheck source=lib.sh
source "$REPO/scripts/lib.sh"
TABLE="${SDRBOX_COMPONENTS:-$REPO/sdrbox/src/sdrbox/components.txt}"
[[ -r "$TABLE" ]] || die "component table not found: $TABLE"

usage() { sed -n '2,/^set -euo/p' "$0" | sed '$d; s/^# \{0,1\}//'; exit "${1:-0}"; }

trim() { local s="$1"; s="${s#"${s%%[![:space:]]*}"}"; printf '%s' "${s%"${s##*[![:space:]]}"}"; }

# rows: "id|pc|live|pi|win|proves|install|label", trimmed, comments dropped.
rows() {
  local line a
  while IFS= read -r line; do
    [[ "$line" =~ ^[[:space:]]*(#|$) ]] && continue
    IFS='|' read -r -a a <<<"$line"
    [[ ${#a[@]} -eq 8 ]] || die "bad line in $TABLE: $line"
    printf '%s|%s|%s|%s|%s|%s|%s|%s\n' "$(trim "${a[0]}")" "$(trim "${a[1]}")" "$(trim "${a[2]}")" \
      "$(trim "${a[3]}")" "$(trim "${a[4]}")" "$(trim "${a[5]}")" "$(trim "${a[6]}")" "$(trim "${a[7]}")"
  done <"$TABLE"
}

col() {  # col <platform> -> column number in rows
  case "$1" in pc) echo 2 ;; live) echo 3 ;; pi) echo 4 ;; win) echo 5 ;; *) die "platform must be pc, live, pi or win (got '$1')" ;; esac
}

row_of() { rows | awk -F'|' -v id="$1" '$1 == id' ; }

# One proof: a program on PATH, an absolute path, py:MODULE, soapy:DRIVER, or docker:NAME
# (a container of that name exists; false where Docker cannot be asked).
proof_ok() {
  case "$1" in
    py:*) (cd / && python3 -c "import ${1#py:}") >/dev/null 2>&1 ;;
    soapy:*) compgen -G "/usr/lib/*/SoapySDR/modules*/lib${1#soapy:}Support.so" >/dev/null \
      || compgen -G "/usr/local/lib/SoapySDR/modules*/lib${1#soapy:}Support.so" >/dev/null \
      || compgen -G "/usr/local/lib/*/SoapySDR/modules*/lib${1#soapy:}Support.so" >/dev/null ;;
    docker:*) have docker && [[ -n $(timeout 20 docker ps -aq --filter "name=^${1#docker:}\$" 2>/dev/null) ]] ;;
    /*) [[ -x "$1" ]] ;;
    sdrdsp) have sdrdsp || { [[ -f "$REPO/sdrdsp/__main__.py" ]] && (cd / && python3 -c 'from gnuradio import gr') >/dev/null 2>&1; } ;;
    *) have "$1" ;;
  esac
}

# is_installed <proves>: the first program decides.
is_installed() { proof_ok "${1%%,*}"; }

# updates <id>: its decoders that are older than this release wants, one a line.
updates() { python3 -I "$REPO/sdrbox/src/sdrbox/decoderpins.py" "$1" || warn "$1: could not compare versions" >&2; }

run() { if [[ ${DRY:-0} == 1 ]]; then echo "+ $*"; else "$@"; fi; }

APT_READY=0
apt_ready() {
  [[ $APT_READY == 1 || ${DRY:-0} == 1 ]] && return 0
  detect_distro
  setup_repos
  APT_READY=1
}

# install_one <id>
install_one() {
  local r id proves install label
  r="$(row_of "$1")"
  [[ -n "$r" ]] || { fail "unknown component: $1 (see: $0 list)"; return 1; }
  IFS='|' read -r id _ _ _ _ proves install label <<<"$r"
  info "$id: $label"
  case "$install" in
    apt:@desktop)
      apt_ready; run install_desktop ;;
    apt:@*)
      apt_ready
      local pkgs=()
      mapfile -t pkgs < <(pkglist "${install#apt:@}")
      run install_each "${pkgs[@]}" ;;
    apt:*)
      apt_ready
      local pkgs=()
      IFS=',' read -r -a pkgs <<<"${install#apt:}"
      run install_each "${pkgs[@]}" ;;
    scripts/01-install.sh*)
      # 01-install.sh calls this script; never the other way round from inside it.
      if [[ -n ${SDRBOX_IN_INSTALL:-} ]]; then warn "$id comes with scripts/01-install.sh"; return 0; fi
      # shellcheck disable=SC2086  # the table's arguments split on purpose
      run bash "$REPO"/$install ;;
    scripts/*)
      # shellcheck disable=SC2086
      run bash "$REPO"/$install ;;
    *) fail "$id: don't know how to install '$install'"; return 1 ;;
  esac
  if [[ ${DRY:-0} != 1 ]] && ! is_installed "$proves"; then
    fail "$id: ${proves%%,*} still not found after the install"
    return 1
  fi
}

cmd_list() {
  local p="${1:-}" c
  if [[ -z "$p" ]]; then rows | cut -d'|' -f1; return; fi
  c=$(col "$p")
  rows | awk -F'|' -v c="$c" '{printf "%-14s %-5s %s\n", $1, $c, $8}'
}

cmd_status() {
  local p="${1:-pc}" c bad=0 id lv proves st
  c=$(col "$p")
  while IFS='|' read -r id lv proves; do
    if is_installed "$proves"; then st=installed; [[ -z $(updates "$id") ]] || st=update
    else st=missing; [[ $lv == base ]] && bad=1; fi
    printf '%-14s %-5s %s\n' "$id" "$lv" "$st"
  done < <(rows | awk -F'|' -v c="$c" '{print $1 "|" $c "|" $6}')
  return $bad
}

cmd_install() {
  local failed=() id
  [[ $# -gt 0 ]] || usage 2
  [[ ${DRY:-0} == 1 ]] || need_root
  for id in "$@"; do install_one "$id" || failed+=("$id"); done
  [[ ${#failed[@]} -eq 0 ]] || { warn "Not installed: ${failed[*]}"; return 1; }
}

cmd_install_defaults() {
  local skip="" p="" c id lv proves todo=() rebuild="" new
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --skip) skip=",$2,"; shift 2 ;;
      --rebuild) rebuild=1; shift ;;
      --no-rebuild) rebuild=0; shift ;;
      *) p="$1"; shift ;;
    esac
  done
  c=$(col "$p")
  [[ -n $rebuild ]] || { [[ $p == pi ]] && rebuild=0 || rebuild=1; }
  while IFS='|' read -r id lv proves; do
    [[ $lv == base ]] || continue
    [[ $skip == *",$id,"* ]] && { info "$id: skipped (--skip)"; continue; }
    if ! is_installed "$proves"; then todo+=("$id"); continue; fi
    new=$(updates "$id")
    if [[ -z $new ]]; then ok "$id: installed"
    elif [[ $rebuild == 1 ]]; then info "$id: ${new//$'\n'/, }; stations use it from their next start"; todo+=("$id")
    else warn "$id: installed, with an update: ${new//$'\n'/, }. Build it with: sudo sdrbox extras install $id"; fi
  done < <(rows | awk -F'|' -v c="$c" '{print $1 "|" $c "|" $6}')
  [[ ${#todo[@]} -gt 0 ]] || { ok "Every default component of the $p platform is installed"; return 0; }
  cmd_install "${todo[@]}"
}

DRY=0
cmd="${1:-}"; [[ $# -gt 0 ]] && shift
args=()
for a in "$@"; do
  case "$a" in
    --dry-run) DRY=1 ;;
    -h|--help) usage ;;
    *) args+=("$a") ;;
  esac
done
case "$cmd" in
  list) cmd_list "${args[@]}" ;;
  status) cmd_status "${args[@]}" ;;
  install) cmd_install "${args[@]}" ;;
  install-defaults) cmd_install_defaults "${args[@]}" ;;
  -h|--help|help|"") usage ;;
  *) usage 2 ;;
esac
