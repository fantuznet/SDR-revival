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
  pciutils usbutils xz-utils zstd parted htop nftables avahi-daemon chrony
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
SDRBOX_YES=1 SDRBOX_USER="$USERNAME" "$SRC/scripts/01-install.sh" --no-docker --with-debs --gpu "${gui[@]}"
command -v sdrbox >/dev/null || { echo "FAIL: sdrbox did not install"; exit 1; }
dpkg -s sdrdsp-vulkan >/dev/null 2>&1 || { echo "FAIL: sdrdsp-vulkan did not install"; exit 1; }
# The compilers were only needed to build sdrdsp-vulkan: mark them as
# automatically installed, so autoremove takes them unless something needs them.
apt-get purge -y -qq glslang-tools libvulkan-dev >/dev/null || true
apt-mark auto gcc make libc6-dev >/dev/null 2>&1 || true
apt-get autoremove --purge -y -qq >/dev/null || true
dpkg -s libvulkan1 mesa-vulkan-drivers >/dev/null || { echo "FAIL: Vulkan runtime went with the build tools"; exit 1; }
# The image installs without recommends (size); add what our packages
# recommend, as apt does on a normal install (decoders, firmware loaders,
# satellite passes, chrony, nftables, uhubctl).
mapfile -t RECS < <(dpkg-query -W -f='${Recommends}\n' sdr-box sdrbox sdrdsp 2>/dev/null | tr ',' '\n' \
  | sed -E 's/\(.*\)//; s/\|.*//; s/^ +//; s/ +$//' | grep . | sort -u)
echo "-- recommended by the SDR box packages"
try_install "${RECS[@]}"
systemctl enable sdrbox-firstboot.service sdrbox-profile.service sdrbox-profile-packages.service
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

# 8. Initramfs with live-boot; a clean image without secrets or IDs.
update-initramfs -u -k all
rm -f /etc/apt/apt.conf.d/99mmdebstrap
apt-get clean
rm -rf /var/lib/apt/lists/* "$SRC/dist" "$MEDIA" /tmp/* /var/log/journal/* 2>/dev/null || true
: > /etc/machine-id
rm -f /var/lib/dbus/machine-id /etc/sdrbox/token
chown -R "$USERNAME:$USERNAME" "$SRC"
echo "== done"
