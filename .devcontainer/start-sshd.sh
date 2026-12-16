#!/bin/sh
# Start sshd (run as root on every container start; see compose.yaml). Safe to run again.
set -eu

host_key=/etc/ssh/host_keys/ssh_host_ed25519_key
public_keys=/mnt/ssh-authorized/authorized_keys
authorized=/etc/ssh/authorized_keys/vscode

# The host key lives in a volume, so the Mac's known_hosts stays valid after a rebuild.
install -d -m 700 /etc/ssh/host_keys
[ -s "$host_key" ] || ssh-keygen -q -t ed25519 -N '' -C stockpilot-devcontainer -f "$host_key"

# Files shared from the Mac may have an owner or mode that sshd rejects, so use a root-owned copy.
install -d -m 755 /run/sshd /etc/ssh/authorized_keys
if [ -s "$public_keys" ]; then
  install -m 644 -o root -g root "$public_keys" "$authorized"
else
  rm -f "$authorized"
  echo "start-sshd: no public key in ~/.config/stockpilot-ssh/authorized_keys on the Mac; SSH logins will fail" >&2
fi

/usr/sbin/sshd -t
pgrep -u root -f '^sshd: /usr/sbin/sshd' >/dev/null || /usr/sbin/sshd
