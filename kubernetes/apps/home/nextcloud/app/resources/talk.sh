#!/bin/sh
# before-starting hook: point Talk at its signaling and TURN servers
# (docs/TALK.md). Talk only reads these from its app config (database), so
# reapply them from env on every start to keep them in sync with SOPS.
# A failing hook aborts the entrypoint and Nextcloud with it, so only warn.
if [ -z "$TALK_SIGNALING_URL" ] || [ -z "$TALK_SIGNALING_SECRET" ] \
  || [ -z "$TALK_TURN_SERVER" ] || [ -z "$TALK_TURN_SECRET" ]; then
  echo "WARNING: talk: a TALK_ variable is empty, skipping" >&2
  exit 0
fi
# --no-interaction so that no prompt can block the start
set_value() {
  php /var/www/html/occ --no-interaction config:app:set spreed "$@" >/dev/null
}
turn() {
  printf '{"schemes":"%s","server":"%s","secret":"%s","protocols":"%s"}' \
    "$1" "$TALK_TURN_SERVER" "$TALK_TURN_SECRET" "$2"
}
# turn: over UDP is the normal way in, turns: over TCP the one for strict
# firewalls. Plain TURN over TCP does not work, as Caddy expects TLS there.
set_value signaling_servers --value="{\"servers\":[{\"server\":\"$TALK_SIGNALING_URL\",\"verify\":true}],\"secret\":\"$TALK_SIGNALING_SECRET\"}" \
  && set_value stun_servers --value="[\"$TALK_TURN_SERVER\"]" \
  && set_value turn_servers --value="[$(turn turn udp),$(turn turns tcp)]" \
  && echo "talk: signaling server set to $TALK_SIGNALING_URL" \
  || echo "WARNING: talk: could not set app config" >&2
exit 0
