#!/usr/bin/env bash
# Restart the whole SDR box suite after a settings change from the dashboard
# (for example a new station position). Run as root by
# sdrbox-suite-restart.service when sdrbox writes /var/lib/sdrbox/suite-restart;
# sdrbox itself runs as user sdr without the rights to do this.
#
#   1. ADS-B map (tar1090): rewrite its .env from the stations file (position)
#      and recreate the container, when it runs.
#   2. OpenWebRX+: restart the container, when it runs.
#   3. sdrbox and the services around it: try-restart (only those running).
#
# Every step is optional: a box without Docker or without the map still
# restarts sdrbox. Output goes to the journal (journalctl -u sdrbox-suite-restart).
set -uo pipefail

STATIONS="${SDRBOX_STATIONS:-/etc/sdrbox/stations.yaml}"
REQUEST="${SDRBOX_SUITE_REQUEST:-/var/lib/sdrbox/suite-restart}"
[[ -r "$REQUEST" ]] && echo "request: $(head -c 300 "$REQUEST")"

running() { docker inspect -f '{{.State.Running}}' "$1" 2>/dev/null | grep -x true >/dev/null; }

if command -v docker >/dev/null 2>&1; then
  if running tar1090; then
    dir=$(docker inspect -f '{{ index .Config.Labels "com.docker.compose.project.working_dir" }}' tar1090 2>/dev/null)
    if [[ -n "$dir" && -d "$dir" ]] && command -v sdrbox >/dev/null 2>&1; then
      echo "ADS-B map: new settings in $dir/.env"
      sdrbox --config "$STATIONS" adsb env --write "$dir/.env" &&
        (cd "$dir" && docker compose up -d --force-recreate) ||
        echo "ADS-B map: could not update (left as it was)"
    else
      docker restart tar1090 >/dev/null && echo "ADS-B map restarted"
    fi
  fi
  if running openwebrx; then
    docker restart openwebrx >/dev/null && echo "OpenWebRX+ restarted"
  fi
fi

units=()
for u in sdr-soapyremote.service sdr-kiosk.service sdrbox.service; do
  systemctl -q is-active "$u" && units+=("$u")
done
if ((${#units[@]})); then
  echo "restarting ${units[*]}"
  systemctl restart "${units[@]}"
fi
echo "SDR box suite restarted"
