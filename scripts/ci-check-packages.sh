#!/usr/bin/env bash
# CI: check that every package in config/packages/*.list resolves on this
# distribution (run inside a ubuntu:26.04 or debian:trixie container as root).
# Fails if a name from base.list, edge.list or kiosk.list is missing; reports the rest.
# Usage: scripts/ci-check-packages.sh [LIST...]   (default: every list)
set -uo pipefail
cd "$(dirname "$(readlink -f "$0")")" || exit 1
# shellcheck source=lib.sh
source ./lib.sh
export DEBIAN_FRONTEND=noninteractive
detect_distro
echo "Checking packages on $PRETTY_NAME"
setup_repos

fail=0
lists=("$@"); [[ ${#lists[@]} -gt 0 ]] || for l in ../config/packages/*.list; do lists+=("$(basename "$l" .list)"); done
for name in "${lists[@]}"; do
  while read -r p; do
    extra=""; [[ $p == sdrpp ]] && extra="$BACKPORTS"
    # shellcheck disable=SC2086
    cand=$(apt-cache policy $p 2>/dev/null | awk '/Candidate:/{print $2}')
    if [[ -n "$extra" && ( -z "$cand" || "$cand" == "(none)" ) ]]; then
      cand=$(apt-cache policy "$p" 2>/dev/null | grep -A1 backports | head -n1 | awk '{print $1}')
    fi
    if [[ -z "$cand" || "$cand" == "(none)" ]]; then
      printf '%-12s %-28s MISSING\n' "$name" "$p"
      [[ $name == base || $name == edge || $name == kiosk ]] && fail=1
    else
      printf '%-12s %-28s %s\n' "$name" "$p" "$cand"
    fi
  done < <(pkglist "$name")
done
# Docker for OpenWebRX+: an engine and a Compose v2 package from the main archive.
if apt_has docker.io; then printf '%-12s %-28s ok\n' docker docker.io
else printf '%-12s %-28s MISSING\n' docker docker.io; fail=1; fi
if c=$(compose_package); then printf '%-12s %-28s ok (Compose v2)\n' docker "$c"
else printf '%-12s %-28s MISSING\n' docker "compose v2 package"; fail=1; fi
exit $fail
