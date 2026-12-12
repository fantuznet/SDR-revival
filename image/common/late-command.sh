#!/bin/sh
# Runs in the installer at the very end, with the new system mounted on
# /target and this ISO on /cdrom. POSIX sh: the Debian installer has only
# busybox. Copies the payload into the new system and runs target-setup.sh
# inside it.
#
#   sh /cdrom/sdrbox/late-command.sh <debian|ubuntu>
#
# A failure here never aborts the install: the system still boots and the
# log in /var/log/sdr-box/install-image.log says what is missing.
set -u
DISTRO="${1:-debian}"
SRC=/cdrom/sdrbox
DEST=/target/opt/sdr-box/media

mkdir -p "$DEST" /target/var/log/sdr-box
cp -a "$SRC/." "$DEST/"

case "$DISTRO" in
  debian) in-target sh /opt/sdr-box/media/target-setup.sh ;;
  ubuntu) curtin in-target --target=/target -- sh /opt/sdr-box/media/target-setup.sh ;;
  *) echo "late-command.sh: unknown distro $DISTRO" >&2 ;;
esac
exit 0
