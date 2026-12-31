#!/bin/bash
# Runs inside the live image (chroot) from image/build-live.sh.
# Installs the SDR box software (scripts/01-install.sh --with-debs, no
# Docker), the desktop, the live tools (sdrbox-live: persistence, installer,
# credentials) and leaves no password, key or host key in the image.
# Nothing here transmits.
set -euo pipefail
MEDIA=/opt/sdr-box/media
SRC=/opt/sdr-box/src
mkdir -p /var/log/sdr-box
exec > >(tee -a /var/log/sdr-box/install-image.log) 2>&1
echo "== sdr-box live image setup $(date -u +%Y-%m-%dT%H:%M:%SZ)"
# shellcheck source=/dev/null
. "$MEDIA/image.env"
USERNAME="$SDRBOX_IMAGE_USER"
ARCH="$SDRBOX_IMAGE_ARCH"
export DEBIAN_FRONTEND=noninteractive LC_ALL=C.UTF-8

# 0. Slim: no translations (except English, German, French, Italian), no
#    documentation (copyright notices stay), no GNOME help pages, only the
#    Xfce wallpapers (Ubuntu's set is 65 MB). dpkg skips
#    these paths from here on, for upgrades on the installed system too
#    (sdrbox-live install keeps the file; delete it there to get them back).
#    Manual pages stay.
cat > /etc/dpkg/dpkg.cfg.d/sdr-box-slim <<'EOF2'
# SDR box live image: documentation and translations left out (image/live/chroot-setup.sh)
path-exclude=/usr/share/doc/*
path-include=/usr/share/doc/*/copyright
path-exclude=/usr/share/help/*
path-exclude=/usr/share/gnome/help/*
path-exclude=/usr/share/info/*
path-exclude=/usr/share/lintian/*
path-exclude=/usr/share/locale/*
path-include=/usr/share/locale/locale.alias
path-include=/usr/share/locale/en*
path-include=/usr/share/locale/de*
path-include=/usr/share/locale/fr*
path-include=/usr/share/locale/it*
path-exclude=/usr/share/man/??/*
path-exclude=/usr/share/man/??_*/*
path-exclude=/usr/share/qt5/translations/*
path-exclude=/usr/share/qt6/translations/*
path-exclude=/usr/share/backgrounds/*
path-include=/usr/share/backgrounds/xfce/*
EOF2
slim_now() {  # what was installed before the rules above
  find /usr/share/doc -mindepth 1 ! -name copyright ! -type d -delete 2>/dev/null || true
  find /usr/share/doc -mindepth 1 -type d -empty -delete 2>/dev/null || true
  rm -rf /usr/share/help/* /usr/share/gnome/help/* /usr/share/info/* /usr/share/lintian/* \
    /usr/share/qt5/translations/* /usr/share/qt6/translations/* 2>/dev/null || true
  find /usr/share/locale -mindepth 1 -maxdepth 1 -type d ! -name 'en*' ! -name 'de*' ! -name 'fr*' ! -name 'it*' \
    -exec rm -rf {} + 2>/dev/null || true
  find /usr/share/man -mindepth 1 -maxdepth 1 -type d ! -name 'man*' -exec rm -rf {} + 2>/dev/null || true
  find /usr/share/backgrounds -mindepth 1 -maxdepth 1 ! -name xfce -exec rm -rf {} + 2>/dev/null || true
}
slim_now

apt-get update -qq
# Best effort: firmware and extras whose names differ between releases.
try_install() {
  local p missing=()
  for p in "$@"; do
    if apt-get install -y -qq "$p" >/dev/null 2>&1; then printf '  %-32s ok\n' "$p"
    else
      printf '  %-32s unavailable\n' "$p"; missing+=("$p")
      # Leave nothing half-configured behind for the next apt-get.
      dpkg --purge --force-depends "$p" >/dev/null 2>&1 || true
      apt-get -f install -y -qq >/dev/null 2>&1 || true
    fi
  done
  [[ ${#missing[@]} -eq 0 ]] || echo "WARN: not installed: ${missing[*]}"
}

# 1. Locale, hostname, keyboard.
sed -i 's/^# *\(en_US.UTF-8 UTF-8\)/\1/' /etc/locale.gen
locale-gen >/dev/null
printf 'LANG=en_US.UTF-8\n' > /etc/default/locale
echo "$SDRBOX_IMAGE_HOSTNAME" > /etc/hostname
printf '127.0.0.1\tlocalhost\n127.0.1.1\t%s\n::1\t\tlocalhost ip6-localhost ip6-loopback\n' \
  "$SDRBOX_IMAGE_HOSTNAME" > /etc/hosts

# 2. Firmware, Secure Boot pieces and tools. Firmware for server network
#    cards, phone/laptop Qualcomm SoCs (on amd64) and NVIDIA's GSP (cards
#    from 2018 on; the GTX 750 era needs none) is left out to keep the image
#    under GitHub's 2 GiB limit for release files; dpkg keeps it out on
#    upgrades too (/etc/dpkg/dpkg.cfg.d/sdr-box-live-firmware).
echo "-- firmware and boot tools"
FW_EXCLUDE=(mellanox netronome liquidio cxgb4 qed bnx2x mrvl/prestera "nvidia/*/gsp" dpaa2 ti-keystone)
[[ "$ARCH" == amd64 ]] && FW_EXCLUDE+=(qcom)
{
  echo "# SDR box live image: firmware left out (image/live/chroot-setup.sh)"
  for d in "${FW_EXCLUDE[@]}"; do echo "path-exclude=/usr/lib/firmware/$d/*"; done
} > /etc/dpkg/dpkg.cfg.d/sdr-box-live-firmware
drop_excluded_firmware() {
  local d
  for d in "${FW_EXCLUDE[@]}"; do
    # shellcheck disable=SC2086  # the pattern must expand
    rm -rf /usr/lib/firmware/$d /lib/firmware/$d 2>/dev/null || true
  done
}
case "$SDRBOX_IMAGE_DISTRO" in
  debian) try_install firmware-linux-free firmware-misc-nonfree firmware-realtek firmware-iwlwifi \
            firmware-atheros firmware-intel-graphics firmware-amd-graphics firmware-mediatek ;;
  ubuntu) try_install linux-firmware ;;
esac
try_install wpasupplicant iw less nano bash-completion \
  pciutils usbutils xz-utils zstd parted htop nftables avahi-daemon libnss-mdns chrony
# The signed shim and GRUB for the ISO's UEFI boot (Secure Boot), unpacked
# without running their maintainer scripts; build-live.sh moves them out.
mkdir -p /var/tmp/sdr-box-signed/debs
(cd /var/tmp/sdr-box-signed/debs &&
  for p in shim-signed "shim-helpers-$ARCH-signed" "grub-efi-$ARCH-signed"; do
    apt-get download "$p" >/dev/null 2>&1 && echo "  $p downloaded" || echo "  $p unavailable"
  done)
for d in /var/tmp/sdr-box-signed/debs/*.deb; do [[ -f "$d" ]] && dpkg-deb -x "$d" /var/tmp/sdr-box-signed/root; done
drop_excluded_firmware
# Ubuntu's NetworkManager leaves wired interfaces to netplan: manage them all.
install -d /etc/NetworkManager/conf.d
: > /etc/NetworkManager/conf.d/10-globally-managed-devices.conf

# 3. The user, before the packages: the sdrbox package reuses it as its
#    service user when it is called "sdr". Empty password: the live console
#    and desktop log in without one; SSH refuses empty passwords.
groupadd -f plugdev
id "$USERNAME" >/dev/null 2>&1 || useradd -m -s /bin/bash -c "SDR box" "$USERNAME"
passwd -d "$USERNAME" >/dev/null
passwd -l root >/dev/null
for g in sudo adm plugdev dialout video audio netdev; do
  getent group "$g" >/dev/null && usermod -aG "$g" "$USERNAME"
done
# Live session only (the installer removes it): sudo without a password.
printf '%s ALL=(ALL) NOPASSWD: ALL\n' "$USERNAME" > /etc/sudoers.d/010-sdr-box-live
chmod 0440 /etc/sudoers.d/010-sdr-box-live

# 4. The SDR box software from the copy of this repository.
echo "-- SDR box software"
gui=(); [[ "$SDRBOX_IMAGE_DESKTOP" == 1 ]] || gui=(--no-gui)
# --gpu: the Vulkan loader, Mesa's Vulkan drivers (Intel, AMD, nouveau/NVK,
# lavapipe on the CPU) and sdrdsp-vulkan, built here from source.
SDRBOX_YES=1 SDRBOX_USER="$USERNAME" "$SRC/scripts/01-install.sh" --no-docker --with-debs --gpu --no-extras "${gui[@]}"
command -v sdrbox >/dev/null || { echo "FAIL: sdrbox did not install"; exit 1; }
dpkg -s sdrdsp-vulkan >/dev/null 2>&1 || { echo "FAIL: sdrdsp-vulkan did not install"; exit 1; }
echo live > /etc/sdr-box-platform  # sdrbox extras: the live column (kept by the installer)
# Everything the shared table (sdrbox/src/sdrbox/components.txt) marks as
# default for the live images, the same list the PC and Pi installs follow:
# decoders, ADS-B on every radio (readsb, airspy_adsb, bladeRF_adsb with the
# ADS-B FPGA for a bladeRF 1 x40/x115; no radio is plugged in at build time,
# so all are asked for), AIS-catcher and acarsdec, the extra decoders. No map
# (tar1090 is a container; the live image has no Docker): the dashboard's
# aircraft list still works. The build fails if one is missing.
skip=openwebrx; [[ "$SDRBOX_IMAGE_DESKTOP" == 1 ]] || skip+=,desktop
SDRBOX_YES=1 SDRBOX_USER="$USERNAME" SDRBOX_BLADERF_SIZE="x40 x115" \
  SDRBOX_AIRSPY_ARCH="$([[ $ARCH == amd64 ]] && echo x86_64 || echo arm64)" \
  "$SRC/scripts/components.sh" install-defaults --skip "$skip" live || true
# The compilers and headers were only needed to build sdrdsp-vulkan, readsb,
# bladeRF_adsb, AIS-catcher and acarsdec: mark them as automatically installed, then remove them
# (image/purge-build-tools.sh keeps the libraries the built programs use).
apt-mark auto gcc make libc6-dev >/dev/null 2>&1 || true
bash "$SRC/image/purge-build-tools.sh" || { echo "FAIL: a program in /usr/local/bin lost a library"; exit 1; }
dpkg -s libvulkan1 mesa-vulkan-drivers >/dev/null || { echo "FAIL: Vulkan runtime went with the build tools"; exit 1; }
# The image installs without recommends (size); add what our packages
# recommend, as apt does on a normal install (decoders, firmware loaders,
# satellite passes, chrony, nftables, uhubctl).
mapfile -t RECS < <(dpkg-query -W -f='${Recommends}\n' sdr-box sdrbox sdrdsp 2>/dev/null | tr ',' '\n' \
  | sed -E 's/\(.*\)//; s/\|.*//; s/^ +//; s/ +$//' | grep . | sort -u)
echo "-- recommended by the SDR box packages"
try_install "${RECS[@]}"
systemctl enable sdrbox-firstboot.service sdrbox-profile.service sdrbox-profile-packages.service
# Security updates by themselves once `sdrbox-live install` put the system on a
# PC; the live session masks them (files/sdr-box-live-generator).
bash "$SRC/image/common/security-updates.sh"
# New releases of the SDR box come with `apt upgrade` (docs/apt-repository.md).
install -D -m 0644 /usr/share/sdrbox/sdr-box.sources /etc/apt/sources.list.d/sdr-box.sources
# Every default component of the live platform is here (after the build tools went).
skip_args=(); [[ "$SDRBOX_IMAGE_DESKTOP" == 1 ]] || skip_args=(--skip desktop)
sdrbox extras check --platform live "${skip_args[@]}" || { echo "FAIL: a default component is missing"; exit 1; }
# The journal: in RAM, and on the USB data disk (SDRBOX-DATA) while one is
# mounted, instead of growing in the RAM overlay or wearing the stick
# (scripts/09-sd-card.sh; the installer gives an installed system a normal one).
if command -v sdr-sd-card >/dev/null; then sdr-sd-card journal-link; else echo "WARN: no sdr-sd-card"; fi
systemctl enable sdr-box-firewall.service 2>/dev/null || echo "WARN: no sdr-box-firewall.service"

# 5. Desktop: Xfce, logged in automatically in the live session.
if [[ "$SDRBOX_IMAGE_DESKTOP" == 1 ]]; then
  echo "-- desktop"
  apt-get install -y -qq xserver-xorg xfce4 xfce4-terminal xfce4-notifyd lightdm lightdm-gtk-greeter \
    dbus-x11 fonts-dejavu-core >/dev/null
  try_install network-manager-gnome falkon mousepad xfce4-taskmanager adwaita-icon-theme
  # A browser for the dashboard (Ubuntu's Firefox is a snap, which a live
  # image cannot carry): Falkon, else GNOME Web.
  command -v falkon >/dev/null || try_install epiphany-browser
  install -d /etc/lightdm/lightdm.conf.d
  printf '[Seat:*]\nautologin-user=%s\nautologin-session=xfce\n' "$USERNAME" \
    > /etc/lightdm/lightdm.conf.d/50-sdr-box-live.conf
  systemctl set-default graphical.target
  home=$(getent passwd "$USERNAME" | cut -d: -f6)
  install -d -o "$USERNAME" -g "$USERNAME" "$home/Desktop"
  for f in "$MEDIA"/files/*.desktop; do
    install -m 0755 -o "$USERNAME" -g "$USERNAME" "$f" "$home/Desktop/"
  done
  # The browser link opens the local dashboard.
  install -D -m 0644 "$MEDIA/files/sdr-box-dashboard.desktop" /usr/share/applications/sdr-box-dashboard.desktop
else
  systemctl set-default multi-user.target
fi

# 6. Live tools: sdrbox-live (persistence, installer, credentials, self-test)
#    and the units that call it at boot.
echo "-- live tools"
install -m 0755 "$MEDIA/sdrbox-live.sh" /usr/sbin/sdrbox-live
for u in "$MEDIA"/files/sdr-live-*.service; do install -m 0644 "$u" /etc/systemd/system/; done
systemctl enable sdr-live-credentials.service sdr-live-installer.service sdr-live-selftest.service
install -d /etc/issue.d
install -m 0644 "$MEDIA/files/sdr-box-live.issue" /etc/issue.d/sdr-box-live.issue
printf '%s\n' "$SDRBOX_IMAGE_PRETTY" > /etc/sdr-box-live-release

# The installer puts GRUB on the target from these packages, without network.
echo "-- GRUB packages for the installer"
mkdir -p /var/lib/sdr-box-live/debs
download_set() {  # download_set <dir> <package>...: the packages and what they still need
  local dir=$1; shift
  install -d "$dir/partial"
  apt-get install -y -qq --download-only -o Dir::Cache::archives="$dir" "$@" >/dev/null
  local rc=$?
  rm -rf "$dir/partial" "$dir/lock"
  return $rc
}
download_set /var/lib/sdr-box-live/debs/efi "grub-efi-$ARCH" "grub-efi-$ARCH-signed" shim-signed \
  || download_set /var/lib/sdr-box-live/debs/efi "grub-efi-$ARCH" \
  || echo "WARN: could not download GRUB for UEFI installs"
if [[ "$ARCH" == amd64 ]]; then
  download_set /var/lib/sdr-box-live/debs/bios grub-pc || echo "WARN: could not download GRUB for BIOS installs"
fi
ls -R /var/lib/sdr-box-live/debs

# 7. SSH on, with host keys made at each boot (never shared between sticks).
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

# 8. Faster boots: live-only service trims, caches made now instead of at
#    every boot.
echo "-- boot speed"
# (The ISO's initramfs is made lean afterwards by build-live.sh with
# slim-initrd.sh, which needs cpio: Ubuntu 26.04 builds with 3cpio.)
try_install cpio
# Live session only (boot=live): no apt/man-db/fstrim timers, a small journal
# (it lives in RAM, or on the stick with persistence).
install -D -m 0755 "$MEDIA/files/sdr-box-live-generator" /usr/lib/systemd/system-generators/sdr-box-live-generator

# Initramfs with live-boot; a clean image without secrets or IDs.
update-initramfs -u -k all
rm -f /etc/apt/apt.conf.d/99mmdebstrap
apt-get clean
rm -rf /var/lib/apt/lists/* "$SRC/dist" "$MEDIA" /tmp/* /var/log/journal/* 2>/dev/null || true
: > /etc/machine-id
rm -f /var/lib/dbus/machine-id /etc/sdrbox/token
chown -R "$USERNAME:$USERNAME" "$SRC"
slim_now
# The caches systemd would otherwise rebuild at every live boot (hwdb, ld.so,
# journal catalog: ConditionNeedsUpdate), then the stamp that says they are
# current. Last, because it records the time of /usr.
systemd-hwdb update 2>/dev/null || udevadm hwdb --update 2>/dev/null || true
ldconfig
journalctl --update-catalog 2>/dev/null || true
command -v fc-cache >/dev/null && fc-cache -s >/dev/null 2>&1 || true
for d in /usr/share/icons/*/; do
  [[ -f "$d/index.theme" ]] && command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q -f "$d" 2>/dev/null || true
done
touch /usr
/usr/lib/systemd/systemd-update-done 2>/dev/null || /lib/systemd/systemd-update-done 2>/dev/null \
  || echo "WARN: no systemd-update-done; caches rebuild at boot"
echo "== done"
