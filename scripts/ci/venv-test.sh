#!/usr/bin/env bash
# CI: the workstation's Python venv step (04-workstation.sh) on a system that
# also has sdrbox's web stack and GNU Radio from apt. Fails if pip changes an
# apt-installed package's requirements (pip check) or the bindings stop importing.
#   docker run --rm -v "$PWD:/src" -w /src debian:trixie scripts/ci/venv-test.sh
set -euo pipefail
REPO="$(cd "$(dirname "$(readlink -f "$0")")/../.." && pwd)"
# shellcheck source=../lib.sh
source "$REPO/scripts/lib.sh"
export DEBIAN_FRONTEND=noninteractive PIP_NO_CACHE_DIR=1
detect_distro
setup_repos
mapfile -t PY < <(pkglist python)
# What else puts Python packages in the system site: sdrbox's Depends and
# Recommends (FastAPI, uvicorn, httpx via starlette) and GNU Radio.
apt-get install -y -qq --no-install-recommends "${PY[@]}" python3-yaml python3-fastapi \
  python3-uvicorn python3-httpx python3-sgp4 gnuradio >/dev/null
venv=$(mktemp -d)/venv
out=$(setup_python_venv "$venv" sigmf jupyterlab pandas 2>&1); echo "$out"
fail=0
if grep -q "need newer versions" <<<"$out"; then echo "NOTE: constrained install fell back"; fi
# Conflicts the distribution ships with are reported but not ours to fail on.
if grep -q "the venv added conflicts\|pip packages failed" <<<"$out"; then
  echo "FAIL: the venv step broke or skipped requirements" >&2; fail=1
fi
"$venv/bin/python" -c 'import SoapySDR, gnuradio.gr, numpy, sigmf, pandas, jupyterlab; print("imports ok, numpy", numpy.__version__)' \
  || { echo "FAIL: imports" >&2; fail=1; }
# The venv must not shadow the system's numpy (GNU Radio is built against it).
sysnp=$(python3 -I -c 'import numpy; print(numpy.__version__)')
venvnp=$("$venv/bin/python" -c 'import numpy; print(numpy.__version__)')
[[ $sysnp == "$venvnp" ]] || { echo "FAIL: venv numpy $venvnp != system $sysnp" >&2; fail=1; }
exit $fail
