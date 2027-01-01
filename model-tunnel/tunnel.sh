#!/bin/sh
# Keeps one port of a model server open for the other containers, through SSH.
#
#   MODEL_TUNNEL_TO        who and where: user@server
#   MODEL_TUNNEL_PORT      the port the model listens on there, on its own 127.0.0.1
#   MODEL_TUNNEL_HOST_KEY  the server's public key, "ssh-ed25519 AAAA...". Without it the first
#                          server that answers is taken for the right one, and its key is printed.
#
# The other containers then use http://model-tunnel:<port>. Nothing is opened on this computer.
set -eu
to=${MODEL_TUNNEL_TO:-}
port=${MODEL_TUNNEL_PORT:-18100}
[ -n "$to" ] || { echo "MODEL_TUNNEL_TO is not set in .env: user@server"; sleep 60; exit 1; }
[ -s /key ] || { echo "MODEL_TUNNEL_KEY_FILE in .env names no SSH key file"; sleep 60; exit 1; }

# A file shared from Windows can be read by everyone, and ssh does not take such a key.
cp /key /tmp/key && chmod 600 /tmp/key
host=${to#*@}
if [ -n "${MODEL_TUNNEL_HOST_KEY:-}" ]; then
  echo "$host $MODEL_TUNNEL_HOST_KEY" > /tmp/known_hosts
  check=yes
else
  : > /tmp/known_hosts
  check=accept-new
fi

while true; do
  echo "$(date -u +%FT%TZ) connecting to $host, port $port"
  # ServerAlive: a link that has gone silent is given up after 45 seconds and made again.
  ssh -N -i /tmp/key -L "0.0.0.0:$port:127.0.0.1:$port" \
    -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=10 -o ExitOnForwardFailure=yes \
    -o ServerAliveInterval=15 -o ServerAliveCountMax=3 \
    -o StrictHostKeyChecking=$check -o UserKnownHostsFile=/tmp/known_hosts "$to" || true
  [ "$check" = yes ] || { echo "put this in .env as MODEL_TUNNEL_HOST_KEY:"; cut -d' ' -f2- /tmp/known_hosts; }
  echo "$(date -u +%FT%TZ) the link ended; trying again in 5 seconds"
  sleep 5
done
