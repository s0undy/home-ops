# Talk

Nextcloud Talk with its high-performance backend: a signaling server in the
cluster and a media server on the VPS. Each participant sends their audio and
video once, and the media server forwards it to the others.

```text
client ──WSS──▶ tunnel ──▶ envoy-external ──▶ signaling ◀──▶ Nextcloud
signaling ──WSS + JWT──▶ Caddy (VPS) ──▶ signaling-proxy ──▶ janus
client ──UDP :443──────────────────────▶ coturn ──▶ janus
client ──TLS :443──▶ Caddy (by SNI) ───▶ coturn ──▶ janus
```

- **Media stays on the VPS.** Calls do not use the home connection for other
  people's streams, and no port is open at home. Calls between clients on the
  LAN also go through the VPS.
- **All media goes through coturn.** Janus is only on the internal `media`
  network, so 443/udp is the only port this adds. TLS on 443 is for clients
  whose firewall blocks UDP.
- **coturn relays to Janus and nothing else.** Everyone in a call gets TURN
  credentials, which would otherwise reach the other containers.
- **The VPS holds no signaling secret.** The signaling server signs its
  requests with a private key, and the VPS has the public one. Whoever takes
  over the VPS can listen to calls, though, as Janus decrypts them.

## Files

| Path | Purpose |
| --- | --- |
| `kubernetes/apps/home/talk-signaling/` | the signaling server |
| `…/talk-signaling/app/secret.sops.yaml` | `server.conf`, the private key and the secrets Nextcloud needs |
| `kubernetes/apps/home/nextcloud/app/resources/talk.sh` | sets Talk's servers every time Nextcloud starts |
| `vps/talk/compose.yaml` | signaling proxy, Janus and coturn |
| `vps/talk/proxy.conf`, `signaling-token.pem` | the proxy's config and the public key it accepts |
| `vps/talk/janus*.jcfg` | Janus's config |
| `vps/talk/secret.sops.env` | `TURN_SECRET` |
| `vps/caddy/Caddyfile` | the `talk-media` site and the `@turn` route |

## DNS

`turn.josefssonit.se` and `talk-media.josefssonit.se` have A and AAAA records to
the VPS, by hand and DNS only, like `hub` (see [TOWONEL.md](TOWONEL.md#dns)).
`signaling` gets its record from its route.

## Settings in Nextcloud

`talk.sh` overwrites the signaling, STUN and TURN servers on every start, so
changes in the admin UI do not last. To go back to Talk's internal signaling,
remove the hook from the HelmRelease, let Nextcloud restart, and run in its
`app` container:

```sh
for key in signaling_servers stun_servers turn_servers; do
  php occ config:app:delete spreed "$key"
done
```

## Checks

```sh
curl -fsS https://signaling.josefssonit.se/api/v1/welcome
curl -fsS https://talk-media.josefssonit.se/welcome
```

- Talk's admin settings show the version of the signaling server.
- The signaling server logs `Connected to https://talk-media.josefssonit.se`.
- To test TURN over TLS, join a call from a network that blocks UDP. In
  `chrome://webrtc-internals`, the selected local candidate is then `relay`
  with the protocol `tls`.

## Operations

- **Traffic:** every participant sends up to 1 Mbit/s of video and receives as
  much from each of the others. Four people on video use about 7 GB an hour.
  HostUp suspends a VPS that has used up its allowance, which also stops mail
  and the tunnel.
- **Updates:** a new image for any part ends the calls in progress, or
  interrupts them until the clients reconnect. Keep the signaling server and
  the proxy on the same version.
- **Janus** has no official image. `mwalbeck/janus-gateway` is a third-party one.
- **Changing the secrets:** `TURN_SECRET` is in both secrets, and must match.
  `SIGNALING_SECRET` must match `secret` under `[nextcloud]` in `server.conf`.
  For a new key pair, replace `token.key` and `vps/talk/signaling-token.pem`.

## Decisions

- **No NATS.** It connects several signaling servers. With one, the server
  passes messages internally (`nats://loopback`).
- **No end-to-end encryption.** Talk can encrypt calls so that Janus only sees
  encrypted streams (`call_end_to_end_encryption`), but it is off, as support in
  the mobile apps is not confirmed.
- **No recording and no dial-in.** Both need further components.
