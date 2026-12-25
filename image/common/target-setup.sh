#!/bin/sh
# Runs inside the freshly installed system (chroot) from late-command.sh.
# Installs the SDR box .debs that build-iso.sh put on the ISO, unpacks the
# repository source, makes sure SSH is on and arms the first-boot wizard.
#
# Nothing here transmits, and no radio needs to be plugged in.
set -u
MEDIA=/opt/sdr-box/media
LOG=/var/log/sdr-box/install-image.log
mkdir -p /var/log/sdr-box /opt/sdr-box/src
exec >>"$LOG" 2>&1
echo "== sdr-box image setup $(date -u +%Y-%m-%dT%H:%M:%SZ)"
. "$MEDIA/image.env" 2>/dev/null || true
USERNAME="${SDRBOX_IMAGE_USER:-sdr}"
export DEBIAN_FRONTEND=noninteractive

# 1. Repository source: always present, so the scripts can be run by hand.
if [ -f "$MEDIA/src/sdr-box-src.tar.gz" ]; then
  tar -xzf "$MEDIA/src/sdr-box-src.tar.gz" -C /opt/sdr-box/src && echo "source unpacked to /opt/sdr-box/src"
  chown -R "$USERNAME:$USERNAME" /opt/sdr-box/src 2>/dev/null || true
fi

# 2. Our packages (sdr-box meta, sdrbox, sdrdsp). Dependencies come from the
#    distro mirror, so this needs the network the installer already used.
if ls "$MEDIA"/debs/*.deb >/dev/null 2>&1; then
  apt-get update || echo "WARN: apt-get update failed"
  if apt-get install -y "$MEDIA"/debs/*.deb; then
    echo "installed: $(cd "$MEDIA/debs" && ls -- *.deb | tr '\n' ' ')"
  else
    echo "WARN: the .debs did not install; run: sudo apt-get install $MEDIA/debs/*.deb"
  fi
else
  echo "no .debs on the image; the first-boot fallback runs scripts/01-install.sh"
fi

# 3. First boot: the packaged wizard if present, else a fallback unit that runs
#    the base installer from the unpacked source once.
unit_exists() { [ -f "/lib/systemd/system/$1" ] || [ -f "/usr/lib/systemd/system/$1" ] || [ -f "/etc/systemd/system/$1" ]; }
if unit_exists sdrbox-firstboot.service; then
  systemctl enable sdrbox-firstboot.service && echo "enabled sdrbox-firstboot.service"
  systemctl enable sdrbox-profile.service sdrbox-profile-packages.service 2>/dev/null \
    && echo "enabled sdrbox-profile.service"
elif [ -x /opt/sdr-box/src/scripts/01-install.sh ]; then
  cat > /etc/systemd/system/sdr-box-image-firstboot.service <<UNIT
[Unit]
Description=SDR box first boot: run the base installer once (image fallback)
Wants=network-online.target
After=network-online.target
ConditionPathExists=!/var/lib/sdr-box/image-firstboot.done

[Service]
Type=oneshot
Environment=SDRBOX_YES=1 SDRBOX_USER=$USERNAME
ExecStart=/opt/sdr-box/src/scripts/01-install.sh
ExecStartPost=/bin/sh -c 'mkdir -p /var/lib/sdr-box && touch /var/lib/sdr-box/image-firstboot.done'
StandardOutput=append:/var/log/sdr-box/firstboot.log
StandardError=append:/var/log/sdr-box/firstboot.log
TimeoutStartSec=3600

[Install]
WantedBy=multi-user.target
UNIT
  systemctl enable sdr-box-image-firstboot.service && echo "enabled sdr-box-image-firstboot.service (fallback)"
fi

# 3b. The PC's default components (sdrbox/src/sdrbox/components.txt: ADS-B,
#     AIS/ACARS, more decoders, ...), the same list the live and Pi images
#     carry. They build from source and download, so once at the first boot
#     with the network up (the packages are already in; the fallback unit
#     above runs 01-install.sh, which does this itself).
if unit_exists sdrbox-firstboot.service && [ -x /opt/sdr-box/src/scripts/components.sh ]; then
  cat > /etc/systemd/system/sdr-box-components.service <<UNIT
[Unit]
Description=SDR box first boot: install the default components once (sdrbox extras)
Wants=network-online.target
After=network-online.target
ConditionPathExists=!/var/lib/sdr-box/components.done

[Service]
Type=oneshot
Environment=SDRBOX_YES=1 SDRBOX_USER=$USERNAME
ExecStart=/opt/sdr-box/src/scripts/components.sh install-defaults --skip openwebrx,desktop pc
ExecStartPost=-/usr/bin/sdrbox firmware install bladerf-hosted --size x115 --if-needed
ExecStartPost=/bin/sh -c 'mkdir -p /var/lib/sdr-box && touch /var/lib/sdr-box/components.done'
StandardOutput=append:/var/log/sdr-box/firstboot.log
StandardError=append:/var/log/sdr-box/firstboot.log
TimeoutStartSec=3600

[Install]
WantedBy=multi-user.target
UNIT
  systemctl enable sdr-box-components.service && echo "enabled sdr-box-components.service"
fi

# 4. SSH on (the unit is ssh.service on both Debian 13 and Ubuntu 26.04).
systemctl enable ssh.service 2>/dev/null || systemctl enable ssh.socket 2>/dev/null || echo "WARN: could not enable ssh"

# 5. Device groups, and a password change on first login when the build
#    generated the password.
for g in plugdev dialout; do getent group "$g" >/dev/null && usermod -aG "$g" "$USERNAME"; done
if [ -s "$MEDIA/authorized_keys" ] && grep -q . "$MEDIA/authorized_keys"; then
  home=$(getent passwd "$USERNAME" | cut -d: -f6)
  install -d -m 0700 -o "$USERNAME" -g "$USERNAME" "$home/.ssh"
  touch "$home/.ssh/authorized_keys"
  while IFS= read -r key; do
    [ -n "$key" ] && ! grep -qxF "$key" "$home/.ssh/authorized_keys" && printf '%s\n' "$key" >> "$home/.ssh/authorized_keys"
  done < "$MEDIA/authorized_keys"
  chown "$USERNAME:$USERNAME" "$home/.ssh/authorized_keys"; chmod 0600 "$home/.ssh/authorized_keys"
  echo "installed SSH keys for $USERNAME"
  # With a key in place, SSH takes keys only: the password hash is inside the
  # image (and the image workflow's artifact), so it must not open SSH too.
  # 10- sorts before Ubuntu's 50-cloud-init.conf, and sshd keeps the first value.
  install -d -m 0755 /etc/ssh/sshd_config.d
  printf '# sdr-box image: an SSH key was installed, so no password logins.\nPasswordAuthentication no\nKbdInteractiveAuthentication no\n' \
    > /etc/ssh/sshd_config.d/10-sdr-box.conf
  echo "SSH password login off (key login only)"
fi
if [ "${SDRBOX_IMAGE_EXPIRE_PASSWORD:-0}" = 1 ]; then
  chage -d 0 "$USERNAME" && echo "password of $USERNAME expires at first login"
fi
echo "== done"
exit 0
