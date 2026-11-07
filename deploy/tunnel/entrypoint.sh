#!/bin/sh
# Optional forwarding helper. Supply all destination settings at runtime.
set -eu

: "${TUNNEL_HOST:?TUNNEL_HOST is required}"
# Accept only a literal hostname/address, never SSH syntax or shell fragments.
[ "${#TUNNEL_HOST}" -le 253 ] || exit 64
case "$TUNNEL_HOST" in ''|*[!A-Za-z0-9.-]*|.*|*.) exit 64;; esac
old_ifs=$IFS; IFS=.; set -- $TUNNEL_HOST; IFS=$old_ifs
for label do
    [ "${#label}" -le 63 ] || exit 64
    case "$label" in ''|-*|*-) exit 64;; esac
done
TUNNEL_PORT="${TUNNEL_PORT:-22}"
: "${TUNNEL_USER:?TUNNEL_USER is required}"
: "${TUNNEL_REMOTE:?TUNNEL_REMOTE is required}"
TUNNEL_LISTEN_PORT="${TUNNEL_LISTEN_PORT:-3128}"
SSH_KEY="${SSH_KEY:-/keys/tunnel_key}"
KNOWN_HOSTS="${KNOWN_HOSTS:-/keys/known_hosts}"

if [ ! -r "$SSH_KEY" ]; then
    echo "tunnel: no readable key at $SSH_KEY" >&2
    exit 1
fi

# The key is mounted read-only from the host, so its mode is whatever the host
# says. Copy it somewhere we own to guarantee the 0600 OpenSSH insists on.
install -m 700 -d /tmp/ssh
install -m 600 "$SSH_KEY" /tmp/ssh/key

# Fail closed when the pinned host key is missing.
test -r "$KNOWN_HOSTS" && test -s "$KNOWN_HOSTS" || {
    echo 'A verified known_hosts file is required' >&2
    exit 1
}
install -m 600 "$KNOWN_HOSTS" /tmp/ssh/known_hosts

# -M 0 leaves the liveness monitoring to ServerAlive*, which is what a keepalive
#      on a single forward wants; autossh's own monitoring port would need a
#      second forward for nothing.
# GatewayPorts=yes because the listener must accept connections from the bot's
#      container, not just this one's loopback.
# ExitOnForwardFailure=yes so a refused forward — a permitopen that does not
#      match, say — kills the process and Docker restarts it, instead of leaving
#      a connected session with no tunnel behind it.
exec autossh -M 0 -N -T \
    -i /tmp/ssh/key \
    -o HostKeyAlias="${TUNNEL_HOST_ALIAS:-$TUNNEL_HOST}" -o CheckHostIP=no -o UpdateHostKeys=no -o HostKeyAlgorithms=ssh-ed25519 \
    -p "$TUNNEL_PORT" \
    -L "0.0.0.0:${TUNNEL_LISTEN_PORT}:${TUNNEL_REMOTE}" \
    -o GatewayPorts=yes \
    -o ExitOnForwardFailure=yes \
    -o IdentitiesOnly=yes \
    -o BatchMode=yes \
    -o ServerAliveInterval=30 \
    -o ServerAliveCountMax=3 \
    -o TCPKeepAlive=yes \
    -o StrictHostKeyChecking=yes -o UserKnownHostsFile=/tmp/ssh/known_hosts \
    "${TUNNEL_USER}@${TUNNEL_HOST}"
