#!/usr/bin/env bash
# CI: check that every package in config/packages/*.list resolves on this
# distribution (run inside a ubuntu:26.04 or debian:trixie container as root).
# Fails if a name from base.list is missing; reports the rest.
set -uo pipefail
cd "$(dirname "$(readlink -f "$0")")" || exit 1
# shellcheck source=lib.sh
source ./lib.sh
export DEBIAN_FRONTEND=noninteractive
detect_distro
echo "Checking packages on $PRETTY_NAME"
setup_repos

fail=0
for list in ../config/packages/*.list; do
  name=$(basename "$list" .list)
  while read -r p; do
    extra=""; [[ $p == sdrpp ]] && extra="$BACKPORTS"
    # shellcheck disable=SC2086
    cand=$(apt-cache policy $p 2>/dev/null | awk '/Candidate:/{print $2}')
    if [[ -n "$extra" && ( -z "$cand" || "$cand" == "(none)" ) ]]; then
      cand=$(apt-cache policy "$p" 2>/dev/null | grep -A1 backports | head -n1 | awk '{print $1}')
    fi
    if [[ -z "$cand" || "$cand" == "(none)" ]]; then
      printf '%-12s %-28s MISSING\n' "$name" "$p"
      [[ $name == base ]] && fail=1
    else
      printf '%-12s %-28s %s\n' "$name" "$p" "$cand"
    fi
  done < <(pkglist "$name")
done
exit $fail
