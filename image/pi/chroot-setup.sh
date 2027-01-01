#!/bin/bash
# Runs inside the Raspberry Pi image (chroot) from image/build-pi.sh.
# Creates the login user, installs the edge-node software with
# scripts/01-install.sh --edge, builds readsb, arms the first-boot wizard and
# leaves the image ready to boot on a Pi 3 or Pi 4. Nothing here transmits.
set -euo pipefail
MEDIA=/opt/sdr-box/media
SRC=/opt/sdr-box/src
# Components this image build leaves out (comma list for components.sh --skip).
pi_component_skips() {
  local s=""
  [[ "${SDRBOX_IMAGE_ADSB:-1}" == 1 ]] || s+=",adsb"
  [[ "${SDRBOX_IMAGE_AIS_ACARS:-1}" == 1 ]] || s+=",ais-acars"
  [[ "${SDRBOX_IMAGE_KIOSK:-1}" == 1 ]] || s+=",kiosk"
  echo "${s#,}"
}
mkdir -p /var/log/sdr-box
exec > >(tee -a /var/log/sdr-box/install-image.log) 2>&1
echo "== sdr-box Pi image setup $(date -u +%Y-%m-%dT%H:%M:%SZ)"
# shellcheck source=/dev/null
. "$MEDIA/image.env"
USERNAME="$SDRBOX_IMAGE_USER"
export DEBIAN_FRONTEND=noninteractive LC_ALL=C.UTF-8

# 1. Hostname (cloud-init sets it again from user-data at first boot).
echo "$SDRBOX_IMAGE_HOSTNAME" > /etc/hostname
if grep -q '^127\.0\.1\.1' /etc/hosts; then
  sed -i -E "s/^127\.0\.1\.1.*/127.0.1.1\t$SDRBOX_IMAGE_HOSTNAME/" /etc/hosts
else
  printf '127.0.1.1\t%s\n' "$SDRBOX_IMAGE_HOSTNAME" >> /etc/hosts
fi

# 2. The login user, before the packages: the sdrbox package then reuses it
#    as its service user when it is called "sdr" (as on the PC images).
groupadd -f plugdev
if ! id "$USERNAME" >/dev/null 2>&1; then
  useradd -m -s /bin/bash -c "SDR box" "$USERNAME"
fi
usermod -p "$SDRBOX_IMAGE_PASSWORD_HASH" "$USERNAME"
for g in sudo adm plugdev dialout video gpio i2c spi netdev; do
  getent group "$g" >/dev/null && usermod -aG "$g" "$USERNAME"
done
home=$(getent passwd "$USERNAME" | cut -d: -f6)
if grep -q . "$MEDIA/authorized_keys" 2>/dev/null; then
  install -d -m 0700 -o "$USERNAME" -g "$USERNAME" "$home/.ssh"
  install -m 0600 -o "$USERNAME" -g "$USERNAME" "$MEDIA/authorized_keys" "$home/.ssh/authorized_keys"
  # With a key in place SSH takes keys only: the password hash is inside the
  # image file, so it must not open SSH too. The console still takes it.
  install -d /etc/ssh/sshd_config.d
  printf 'PasswordAuthentication no\nKbdInteractiveAuthentication no\n' > /etc/ssh/sshd_config.d/10-sdr-box.conf
  echo "SSH keys installed for $USERNAME; SSH password login off"
fi
if [[ "${SDRBOX_IMAGE_FIRST_BOOT_CREDENTIALS:-0}" == 1 ]]; then
  # Published image: no password or key inside; the first boot reads them
  # from sdrbox-credentials.txt on the boot partition.
  install -D -m 0755 "$MEDIA/first-boot-credentials.sh" /usr/lib/sdr-box/image/first-boot-credentials.sh
  printf '%s\n' "$USERNAME" > /usr/lib/sdr-box/image/user
  install -m 0644 "$MEDIA/sdr-image-credentials.service" /etc/systemd/system/
  systemctl enable sdr-image-credentials.service
  echo "login is set at the first boot from sdrbox-credentials.txt"
fi
if [[ "$SDRBOX_IMAGE_EXPIRE_PASSWORD" == 1 ]]; then
  chage -d 0 "$USERNAME"
  echo "generated password expires at first login"
fi
# Raspberry Pi OS would ask for a new user on the console at first boot.
if [[ "$SDRBOX_IMAGE_DISTRO" == raspios ]]; then
  systemctl disable userconfig.service >/dev/null 2>&1 || true
  systemctl mask userconfig.service >/dev/null 2>&1 || true
  # With it goes its SSH banner ("SSH may not work until a valid user has been
  # set up"): this image has its user.
  rm -f /etc/ssh/sshd_config.d/rename_user.conf
fi
chown -R "$USERNAME:$USERNAME" "$SRC"

# 3. Firmware no Pi can load (PC graphics, PCIe Wi-Fi, server network
#    cards): about 600 MB on Ubuntu, whose kernel pulls in all of
#    linux-firmware. dpkg skips these files from now on, upgrades included
#    (image/pi/sdr-box-pi-firmware.conf); the ones already here go now.
install -D -m 0644 "$MEDIA/sdr-box-pi-firmware.conf" /etc/dpkg/dpkg.cfg.d/sdr-box-pi-firmware
drop_excluded_firmware() {
  local conf=/etc/dpkg/dpkg.cfg.d/sdr-box-pi-firmware f p q keep n=0 before
  local -a ex=() in=()
  while IFS= read -r p; do
    case "$p" in
      path-exclude=*) ex+=("${p#path-exclude=}") ;;
      path-include=*) in+=("${p#path-include=}") ;;
    esac
  done < "$conf"
  before=$(du -sm /usr/lib/firmware 2>/dev/null | cut -f1)
  while IFS= read -r -d '' f; do
    for p in "${ex[@]}"; do
      # shellcheck disable=SC2053  # glob match, as dpkg does (* spans /)
      [[ "$f" == $p ]] || continue
      keep=""
      for q in "${in[@]}"; do
        # shellcheck disable=SC2053
        [[ "$f" == $q ]] && keep=1
      done
      [[ -n "$keep" ]] || { rm -f "$f"; n=$((n + 1)); }
      break
    done
  done < <(find /usr/lib/firmware \( -type f -o -type l \) -print0 2>/dev/null)
  find /usr/lib/firmware -mindepth 1 -type d -empty -delete 2>/dev/null || true
  echo "firmware: $n files no Pi can load removed, /usr/lib/firmware ${before:-?} MB -> $(du -sm /usr/lib/firmware 2>/dev/null | cut -f1) MB"
}
drop_excluded_firmware

# 4. Software: the edge node install, from the copy of this repository.
if [[ "$SDRBOX_IMAGE_PACKAGES" == 1 ]]; then
  SDRBOX_YES=1 SDRBOX_USER="$USERNAME" "$SRC/scripts/01-install.sh" --edge --with-debs --no-extras
  echo pi > /etc/sdr-box-platform  # sdrbox extras: the pi column
  # Everything the shared table (sdrbox/src/sdrbox/components.txt) marks as
  # default for the Pi, the same list the PC and live images follow: sdrdsp
  # with GNU Radio (spectrum, listen, hunter, gadgets, experiments, transmit),
  # decoders, ADS-B on every radio (readsb, airspy_adsb, bladeRF_adsb with the
  # ADS-B FPGA for a bladeRF 1 x40/x115: no radio is plugged in at build time,
  # so all are asked for), AIS-catcher and acarsdec (they drive the node's
  # RTL sticks and Airspy themselves) and the touch kiosk (starts by itself
  # when a touch screen is connected; sdrbox-kiosk.txt on the boot partition
  # changes that). SDRBOX_IMAGE_ADSB/_AIS_ACARS/_KIOSK=0 leave one out.
  skip=$(pi_component_skips)
  SDRBOX_YES=1 SDRBOX_USER="$USERNAME" SDRBOX_BLADERF_SIZE="x40 x115" \
    "$SRC/scripts/components.sh" install-defaults --skip "$skip" pi || true
  # The first-boot wizard writes /etc/sdrbox/stations.yaml for the radios
  # found (edge profile on a Pi) and starts sdrbox.
  systemctl enable sdrbox-firstboot.service
  # A profile on the boot partition (sdrbox-profile.tar.gz) is applied at the
  # first boot; compressed swap in RAM for the Pi's 1-4 GB.
  systemctl enable sdrbox-profile.service sdrbox-profile-packages.service
  apt-get install -y -q systemd-zram-generator || echo "WARN: no systemd-zram-generator"
  # SoapyRemote has no login and can bypass the TX guard. The firewall keeps
  # 55132 loopback-only and the service stays disabled until the owner puts
  # exact /32 or /128 peers in SDR_SOAPYREMOTE_NETS. Dashboard access retains
  # the broader SDR_ALLOWED_NETS policy.
  systemctl enable sdr-box-firewall.service
  # The compiler and headers were only needed to build readsb, bladeRF_adsb,
  # AIS-catcher and acarsdec: about 200 MB less on the card (06-adsb.sh and
  # 10-ais-acars.sh reinstall them).
  bash "$SRC/image/purge-build-tools.sh"
  sdrbox extras check --platform pi --skip "$skip" || { echo "FAIL: a default component is missing"; exit 1; }
fi
# Security updates by themselves, on Raspberry Pi OS as on Ubuntu. Without
# packages in the image, the first boot sets this up too (below).
[[ "$SDRBOX_IMAGE_PACKAGES" == 1 ]] && "$SRC/image/common/security-updates.sh"
# New releases of the SDR box come with `apt upgrade` (docs/apt-repository.md).
[[ "$SDRBOX_IMAGE_PACKAGES" == 1 ]] &&
  install -D -m 0644 /usr/share/sdrbox/sdr-box.sources /etc/apt/sources.list.d/sdr-box.sources
# SD-card low-write mode: journal and /tmp in RAM, commit=60, no swap file
# (scripts/09-sd-card.sh; `sudo sdr-sd-card remove` undoes it). The journal,
# the decoded-message database and recordings go to a USB disk labelled
# SDRBOX-DATA when one is plugged in (sdrbox storage).
"$SRC/scripts/09-sd-card.sh" install
if [[ "$SDRBOX_IMAGE_PACKAGES" != 1 ]]; then
  # No packages in the image: install them at the first boot, over the network.
  cat > /etc/systemd/system/sdr-box-image-firstboot.service <<UNIT
[Unit]
Description=SDR box first boot: install the edge node software once (image fallback)
Wants=network-online.target
After=network-online.target
ConditionPathExists=!/var/lib/sdr-box/image-firstboot.done

[Service]
Type=oneshot
Environment=SDRBOX_YES=1 SDRBOX_USER=$USERNAME "SDRBOX_SKIP_EXTRAS=$(pi_component_skips)"
ExecStart=$SRC/scripts/01-install.sh --edge --with-debs
ExecStartPost=-$SRC/image/common/security-updates.sh
ExecStartPost=-/usr/bin/install -D -m 0644 /usr/share/sdrbox/sdr-box.sources /etc/apt/sources.list.d/sdr-box.sources
ExecStartPost=/bin/sh -c 'mkdir -p /var/lib/sdr-box && touch /var/lib/sdr-box/image-firstboot.done'
ExecStartPost=/bin/systemctl --no-block start sdrbox-firstboot.service
StandardOutput=append:/var/log/sdr-box/firstboot.log
StandardError=append:/var/log/sdr-box/firstboot.log
TimeoutStartSec=3600

[Install]
WantedBy=multi-user.target
UNIT
  systemctl enable sdr-box-image-firstboot.service
fi

# 5. SSH on, with host keys made on the Pi at first boot (never shared
#    between images).
cat > /etc/systemd/system/sdr-ssh-hostkeys.service <<'UNIT'
[Unit]
Description=Create SSH host keys on the first boot of an SDR box image
ConditionPathExists=!/etc/ssh/ssh_host_ed25519_key
# No default dependencies: ssh.socket (Ubuntu) starts before basic.target,
# so ordering this after basic.target as well made a cycle that systemd
# broke by dropping ssh.socket.
DefaultDependencies=no
After=local-fs.target
Before=ssh.service ssh.socket sockets.target shutdown.target
Conflicts=shutdown.target

[Service]
Type=oneshot
ExecStart=/usr/bin/ssh-keygen -A

[Install]
WantedBy=multi-user.target
UNIT
systemctl enable sdr-ssh-hostkeys.service
systemctl enable ssh.service 2>/dev/null || systemctl enable ssh.socket
rm -f /etc/ssh/ssh_host_*
# Ubuntu's Pi image leaves systemd-networkd off and counts on netplan to start
# it, but netplan's part has run before cloud-init writes the network settings:
# the first boot stayed without network until a restart. netplan still decides
# what to wait for (wait-online would hold a Pi without a cable for 2 minutes).
if [[ "$SDRBOX_IMAGE_DISTRO" == ubuntu ]]; then
  systemctl enable systemd-networkd.service
  systemctl disable systemd-networkd-wait-online.service
fi

# 6. Hardware watchdog: a Pi left alone in a shack reboots by itself if the
#    kernel or systemd hangs. The Broadcom watchdog (bcm2835_wdt, loaded on
#    both distros) allows at most about 15 s; systemd pings it.
install -d /etc/systemd/system.conf.d
cat > /etc/systemd/system.conf.d/50-sdr-box-watchdog.conf <<'WD'
# Installed by the SDR box Pi image (image/pi/chroot-setup.sh).
[Manager]
RuntimeWatchdogSec=15s
RebootWatchdogSec=2min
WD

# 7. Leave a clean image.
apt-get clean
rm -rf /var/lib/apt/lists/* "$SRC/dist" /tmp/* 2>/dev/null || true
echo "== done"
