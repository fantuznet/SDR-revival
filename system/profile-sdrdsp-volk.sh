# shellcheck shell=sh
# VOLK profile for this computer's CPU (sdrdsp-volk.service, docs/acceleration.md),
# for GNU Radio programs started from a shell. Your own VOLK_CONFIGPATH wins.
if [ -z "${VOLK_CONFIGPATH:-}" ] && [ -f /var/lib/sdrdsp/volk/current/volk/volk_config ]; then
  VOLK_CONFIGPATH=/var/lib/sdrdsp/volk/current
  export VOLK_CONFIGPATH
fi
