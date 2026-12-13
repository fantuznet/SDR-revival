#!/bin/bash
# First boot of a published SDR box Pi image (built with
# --first-boot-credentials): set the login from sdrbox-credentials.txt on the
# boot partition, so no password or key is baked into the public image.
# Run once by sdr-image-credentials.service, before SSH starts.
set -euo pipefail
BOOT=/boot/firmware
FILE="$BOOT/sdrbox-credentials.txt"
USERNAME="$(cat /usr/lib/sdr-box/image/user)"
home=$(getent passwd "$USERNAME" | cut -d: -f6)
log() { echo "sdr-image-credentials: $*"; }

password=""; keys=()
if [[ -f "$FILE" ]]; then
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line%$'\r'}"
    case "$line" in
      password=*) password="${line#password=}" ;;
      ssh_key=?*) keys+=("${line#ssh_key=}") ;;
    esac
  done < "$FILE"
fi

if [[ ${#keys[@]} -gt 0 ]]; then
  install -d -m 0700 -o "$USERNAME" -g "$USERNAME" "$home/.ssh"
  touch "$home/.ssh/authorized_keys"
  for k in "${keys[@]}"; do
    if [[ "$k" =~ ^(ssh-|ecdsa-|sk-)[A-Za-z0-9@.-]+\ [A-Za-z0-9+/=]+(\ .*)?$ ]]; then
      grep -qxF "$k" "$home/.ssh/authorized_keys" || printf '%s\n' "$k" >> "$home/.ssh/authorized_keys"
    else
      log "skipped a line that is not an SSH public key"
    fi
  done
  chown "$USERNAME:$USERNAME" "$home/.ssh/authorized_keys"; chmod 0600 "$home/.ssh/authorized_keys"
  if [[ -s "$home/.ssh/authorized_keys" ]]; then
    install -d /etc/ssh/sshd_config.d
    printf 'PasswordAuthentication no\nKbdInteractiveAuthentication no\n' > /etc/ssh/sshd_config.d/10-sdr-box.conf
    log "SSH keys installed for $USERNAME; SSH password login off"
  fi
fi

if [[ -n "$password" ]]; then
  printf '%s:%s\n' "$USERNAME" "$password" | chpasswd
  log "password set for $USERNAME from $FILE"
elif [[ -s "$home/.ssh/authorized_keys" ]]; then
  # Keys only: no password to type, so sudo must not ask for one (as on
  # Raspberry Pi OS); the console login stays locked.
  printf '%s ALL=(ALL) NOPASSWD: ALL\n' "$USERNAME" > /etc/sudoers.d/010-sdr-box-nopasswd
  chmod 0440 /etc/sudoers.d/010-sdr-box-nopasswd
  log "no password given: $USERNAME logs in with the SSH key, sudo without password"
else
  password="$(head -c 12 /dev/urandom | base64 | tr -d '/+=' | cut -c1-12)"
  printf '%s:%s\n' "$USERNAME" "$password" | chpasswd
  chage -d 0 "$USERNAME"
  umask 077
  printf 'user: %s\npassword: %s\n(you must change it at the first login; then delete this file)\n' \
    "$USERNAME" "$password" > "$BOOT/sdrbox-password.txt"
  install -d /etc/issue.d
  printf 'SDR box first boot: user %s, password %s (change it at login)\n\n' "$USERNAME" "$password" \
    > /etc/issue.d/sdr-box-password.issue
  log "random password for $USERNAME in $BOOT/sdrbox-password.txt and on the console"
fi
password=""

# Leave no password on the card.
if [[ -f "$FILE" ]]; then
  sed -i -E 's/^password=.*/# password=(applied at the first boot and removed)/' "$FILE"
fi
mkdir -p /var/lib/sdr-box
touch /var/lib/sdr-box/credentials.done
