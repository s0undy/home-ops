# Towonel

Public traffic reaches the cluster through [towonel](https://towonel.dev/docs/),
a self-hosted TLS passthrough tunnel that routes by SNI. It replaced the
Cloudflare tunnel on 2026-12-07.

- A VPS (`hub.josefssonit.se`) runs the towonel **hub** (control plane) and
  **edge** (data plane) in one container, with Caddy in front as its own
  stack.
- The **agent** runs in the cluster, dials out to the edge over iroh QUIC and
  forwards each connection to `envoy-external`.
- TLS is never terminated on the VPS: Envoy terminates it with the
  cert-manager wildcard. The client's real IP travels along in PROXY v2
  headers.

```text
client ──TLS :443──▶ Caddy (VPS) ──PROXY v2──▶ edge towonel:4443
edge ══iroh QUIC, UDP 51820══ towonel-agent ──PROXY v2──▶ envoy-external:443
client ──HTTP :80───▶ Caddy: 301 to https://
agent ──HTTPS :8443─▶ Caddy (Let's Encrypt) ──HTTP──▶ hub towonel:8443
```

Versions: towonel 1.16.0 (`towonel-node` image and the agent chart), Caddy
2.11.9 (`bjw-s-labs/caddy-l4`), doco-cd 0.140.0. Renovate tracks all of
them; move the node image and the agent chart together.

## Files

| Path | Purpose |
| --- | --- |
| `vps/.doco-cd.yml` | doco-cd deploy config: every directory under `vps/` is a stack |
| `vps/*/.doco-cd.yml` | per-stack overrides: doco-cd's timeout, towonel's `depends_on` |
| `vps/doco-cd/compose.yaml` | self-updating doco-cd, polls `main` every 5 min |
| `vps/caddy/compose.yaml` | Caddy on :80, :443 and :8443; creates the `edge` network |
| `vps/caddy/Caddyfile` | routing on :443, the hub site and the :80 redirect |
| `vps/caddy/secret.sops.env` | `ACME_EMAIL` |
| `vps/towonel/compose.yaml` | hub + edge on the `edge` network, `data` volume |
| `vps/age.key` | VPS age key, **gitignored**; also in the password manager |
| `.sops.yaml` | `vps/*.sops.env` is encrypted to the cluster key and the VPS key |
| `kubernetes/apps/network/towonel-agent/` | agent chart (2 replicas) and the `external` DNSEndpoint |
| `…/towonel-agent/app/secret.sops.yaml` | invite token (`TOWONEL_INVITE_TOKEN`) |
| `kubernetes/apps/network/envoy-gateway/app/envoy.yaml` | `envoy-external` policy: optional PROXY v2, no HTTP/3 |
| `kubernetes/apps/network/cloudflare-dns/` | external-dns, DNS-only records |

## How it runs

### VPS

Two stacks share the `edge` bridge network (`10.250.0.0/24` and
`fd00:ed9e::/64`), which the caddy stack creates. Only Caddy publishes TCP
ports (80, 443, 8443); towonel publishes only 51820/udp for iroh. Caddy
routes:

| Listener | Match | Destination |
| --- | --- | --- |
| :443 | SNI `hub.josefssonit.se` | Caddy's own :8443 with PROXY v2 |
| :443 | any other TLS | edge `towonel:4443` with PROXY v2 |
| :8443 | `hub.josefssonit.se` | TLS terminated, then hub `towonel:8443` over HTTP |
| :80 | any host | `301` to `https://{host}{uri}`; ACME HTTP-01 first |

Agents and the CLI use `https://hub.josefssonit.se:8443`: the URL is baked
into the invite token. Caddy holds the hub's Let's Encrypt certificate; the
hub runs without TLS (no `TOWONEL_HUB_TLS_ACME_EMAIL`) and takes the client
address from `X-Forwarded-For` because the `edge` subnets are listed in
`TOWONEL_HUB_TRUSTED_PROXIES`. Its rate limit is per client address, so
that list must keep matching the network.

The edge requires PROXY v2 from the `edge` subnets
(`TOWONEL_EDGE_PROXY_PROTOCOL_TRUSTED`); :4443 is not published.

The network has IPv6 so that Docker NATs published ports over IPv6 too. On
an IPv4-only network, Docker maps the host's IPv6 ports to the container's
IPv4 address, and IPv6 clients would lose their address.

Firewall: 22/tcp, 80/tcp, 443/tcp, 8443/tcp and 51820/udp (iroh) inbound;
everything else denied. Docker's own rules accept published ports ahead of
a host firewall such as ufw, so publish nothing else.

Health: the edge serves `/health` on `127.0.0.1:9090`, the hub `/v1/health`
on :8443 (plain HTTP). The compose healthcheck uses both; the image's own
check speaks HTTPS and would fail.

doco-cd polls `main` every 5 minutes and redeploys what changed under
`vps/`. It finds the stacks by directory (`auto_discovery`) and removes a
stack whose directory is deleted, keeping its volumes. towonel deploys after
caddy (`depends_on`). A change to the Caddyfile recreates only Caddy, which
drops the tunnel for a few seconds until the agents reconnect.

### DNS

- `hub.josefssonit.se`: A `64.112.124.252` and AAAA `2a13:7c82:110:22::`,
  created by hand in Cloudflare, **DNS only**.
- `external.${SECRET_DOMAIN}`: CNAME to `hub`, from the DNSEndpoint in
  `towonel-agent/app/dnsendpoint.yaml`.
- Every HTTPRoute on `envoy-external` gets a CNAME to `external`. All
  records are DNS only: a proxied record would make Cloudflare terminate
  TLS and the PROXY header would carry Cloudflare's IP.

On the LAN, UniFi DNS answers `external.*` with the `envoy-external`
LoadBalancer address, so LAN clients bypass the VPS.

### Cluster

- The agent publishes `${SECRET_DOMAIN}` and `*.${SECRET_DOMAIN}` in
  passthrough mode to `envoy-external.network.svc.cluster.local:443`.
- Both replicas redeem the invite token on every start and keep their own
  edge session, so a pod restart or a rebuilt cluster reconnects by itself
  as long as the hub keeps its data. They connect directly over QUIC from
  behind NAT; no relay is configured.
- `envoy-external` reads PROXY v2 (optional, see below) and does not
  advertise HTTP/3.

## Setting up the VPS

From an empty VPS to a running hub:

1. Install Docker Engine with the compose plugin. The public IPv4 and IPv6
   addresses must sit on an interface (`ip addr`).
2. Set up the firewall as listed above. Docker needs ip6tables, which
   recent versions enable by default (`docker info` lists it).
3. Create the hub's A and AAAA records in Cloudflare (DNS only).
4. Copy the VPS age key:

   ```sh
   ssh root@hub.josefssonit.se 'install -d -m 700 /opt/doco-cd'
   scp vps/age.key root@hub.josefssonit.se:/opt/doco-cd/age.key
   ```

   If doco-cd logs a permission error reading `/run/secrets/sops_age_key`,
   loosen the file's mode (`chmod 644`).
5. Bootstrap doco-cd once. It creates the `doco-cd` stack, which then
   deploys `towonel`; never run it again on the same host:

   ```sh
   docker volume create doco-cd_data
   # the remaining stacks are found by auto-discovery
   docker run --rm \
     -v /var/run/docker.sock:/var/run/docker.sock \
     -v doco-cd_data:/data \
     -v /opt/doco-cd/age.key:/run/secrets/sops_age_key:ro \
     -e SELF_UPDATE_ENABLED=true \
     -e DEPLOY_CONFIG_BASE_DIR=vps/ \
     -e SOPS_AGE_KEY_FILE=/run/secrets/sops_age_key \
     -e POLL_CONFIG="- url: https://github.com/s0undy/home-ops.git
     reference: main" \
     ghcr.io/kimdre/doco-cd:0.140.0 apply-self --bootstrap
   ```

6. Check: `docker compose ls` lists `caddy`, `doco-cd` and `towonel`,
   `docker ps` shows `towonel` as healthy, `docker logs caddy` shows the hub
   certificate obtained, and from outside
   `curl -fsS https://hub.josefssonit.se:8443/v1/health` answers `ok`.
7. Create the invite. One invite is one tenant, and hostnames cannot be
   added later:

   ```sh
   docker exec -e TOWONEL_HUB_OPERATOR_API_KEY_PATH=/data/operator.key \
     towonel towonel invite create \
     --name home-ops --hostnames 'josefssonit.se,*.josefssonit.se'
   ```

   The CLI looks for `operator.key` in its working directory, so pass the
   path to every admin command. Its default hub address,
   `http://127.0.0.1:8443`, reaches the plain-HTTP hub. The token carries
   `TOWONEL_HUB_PUBLIC_URL`.

## Connecting the agent

1. Put the `tt_inv_2_…` token in the agent's secret:

   ```sh
   sops edit kubernetes/apps/network/towonel-agent/app/secret.sops.yaml
   ```

2. Commit, push and `just kube reconcile`. Both pods should log
   `edge session established`, and `docker logs towonel` on the VPS
   `dynamic route update applied` with `hostnames` above 0.
3. Test through the VPS regardless of DNS:

   ```sh
   curl -s --resolve echo.josefssonit.se:443:64.112.124.252 \
     https://echo.josefssonit.se/ | jq '.headers["X-Forwarded-For"]'
   ```

   Expect the wildcard certificate and your public IP.

If an agent cannot connect, try in order: `disableUdpGso: true` (pod
datapaths that drop offloaded UDP sends), `hostNetwork: true`, then an iroh
relay on the VPS with `TOWONEL_HUB_RELAY_URL`
(<https://towonel.dev/docs/self-hosted/relay/>; its default :8443 clashes
with the hub, so remap it).

## Operations

- **Backup:** the `towonel_data` volume holds the hub's database and keys
  (`node.key`, `operator.key`, `hub_kek.key`, `invite_hash.key`). Losing it
  means a new hub identity and a new invite. `caddy_data` holds only
  certificates, which Caddy obtains again.

  ```sh
  docker run --rm -v towonel_data:/data:ro -v /root:/backup alpine \
    tar czf /backup/towonel-data.tgz -C /data .
  ```

  Store the archive like a secret, off the VPS.
- **Updates:** merge the Renovate PRs. The VPS images deploy through
  doco-cd within 5 minutes; the agent chart through Flux. To deploy at once,
  `docker kill --signal=HUP` the doco-cd container.
- **Certificate problems:** `docker logs caddy`. For testing, add
  `acme_ca https://acme-staging-v02.api.letsencrypt.org/directory` to the
  Caddyfile's global block. Let's Encrypt allows 5 failed validations per
  hostname per hour.
- **Checks:**

  ```sh
  curl -fsS https://hub.josefssonit.se:8443/v1/health
  curl -sI http://echo.josefssonit.se/x   # 301 to https, Server: Caddy
  ```

  Run them from outside the LAN, or add `--resolve` with the VPS address.

## Other sites on the VPS

Caddy owns :443. Every TLS connection goes to the edge unless its SNI
matches a name in `@hub` (or another route placed before `@tls`); those
Caddy serves itself. A site listed there wins over the agent's
`*.josefssonit.se` claim.

To add a site:

1. Create `vps/<site>/compose.yaml` with no published ports, joining the
   network like towonel does (`name: edge`, `external: true`), and a
   `vps/<site>/.doco-cd.yml` with `depends_on: [caddy]`. Auto-discovery
   picks it up.
2. Extend `vps/caddy/Caddyfile`: add the name to `@hub` (rename the matcher
   to suit) and a site block:

   ```caddyfile
   blog.example.se {
   	reverse_proxy <service>:<port>
   }
   ```

   The site is served on Caddy's :8443 listener, reached through :443 with
   PROXY v2, so it sees the client's address. It is also reachable on :8443
   directly.
3. Point the site's DNS at the VPS by hand.
4. Check: `caddy validate` passes (run it from the image with the file
   mounted), the site serves a Let's Encrypt certificate, and a cluster
   hostname still reaches Envoy.

Mail does not need :443: SMTP (25/465/587) and IMAP (993) get their own
firewall rules; only webmail, admin UI, autoconfig or MTA-STS go through
Caddy as sites. Confirm outbound port 25 is open and reverse DNS (PTR) can
be set before running mail here.

## Decisions and limitations

### Hub certificate

Caddy, not the hub, obtains the certificate: with the hub's own ACME
(TLS-ALPN-01) the challenge is answered only on the hub's listener, so
Caddy had to pass hub traffic through raw and the image's healthcheck could
never pass. Caddy can answer HTTP-01 on :80 and TLS-ALPN-01 on :443 (the
`@hub` route, which must stay before `@tls`).

### Hub on :8443

The invite token carries `https://hub.josefssonit.se:8443`, and agents
redeem it on every start, so Caddy keeps serving the hub on :8443. The hub
already answers on :443. To close :8443, set `TOWONEL_HUB_PUBLIC_URL` to
`https://hub.josefssonit.se`, create a new invite, give it to the agents,
then drop the port from the caddy stack and the firewall.

### PROXY protocol stays optional

LAN clients (via UniFi DNS) and in-cluster hairpin traffic (the CoreDNS
rewrite) reach `envoy-external` without a PROXY header, so
`proxyProtocol.optional` stays `true`. The cost: a client that reaches
Envoy directly (LAN or cluster, not the internet) can send its own PROXY
header and claim any source address. Acceptable while nothing grants access
by client IP.

### HTTP/3

Off for `envoy-external`; `envoy-internal` keeps it. Possible, but not
worth it:

- The edge forwards UDP by port only (`agent.udpServices`), not by name, so
  UDP 443 on the VPS would belong to the cluster and VPS-local sites could
  not offer h3.
- Agents may publish UDP 443 only when the hub sets
  `TOWONEL_HUB_ALLOW_PRIVILEGED_PORTS=true`, which opens every port below
  1024 to every tenant.
- UDP services have no PROXY protocol option, and Envoy cannot read PROXY
  on a QUIC listener, so h3 requests would reach Envoy from the agent pod's
  IP. Browsers prefer h3 once they see `alt-svc`, so most browser traffic
  would lose its client IP.
- QUIC would ride inside the agent↔edge QUIC tunnel, so little of h3's
  benefit survives to Envoy.

### HTTP on :80

Caddy redirects every name to HTTPS, as Cloudflare did. The edge's
`TOWONEL_EDGE_HTTP_LISTEN_ADDR` could instead route :80 by Host header to
Envoy's :80, with nothing gained over a redirect.

### IPv6

The VPS has `2a13:7c82:110:22::/64` on `eth0`. HostUp shows
`2a13:7c82:110::/56` with the gateway in block `00`, which suggests one /64
per VPS; ask HostUp before using other addresses. The host address ends in
`::` (all-zero interface ID, the subnet-router anycast address); it works
on a non-routing host, but `::1` would be tidier if IPv6 problems ever show
up.

### Compared to Cloudflare

No WAF, DDoS protection, caching or Access in front of the apps: Envoy and
the VPS are directly exposed.

## Sources

- <https://towonel.dev/docs/> (architecture, hub/docker, agent/kubernetes,
  agent/docker, relay, reverse-proxy, operations, tls-modes, tcp-udp)
- towonel v1.16.0 source, <https://git.ow-ops.eu/towonel/towonel>:
  `crates/towonel-node/src/hub/acme.rs` (`EdgeAlpnSolver`),
  `crates/towonel-node/src/edge/mod.rs` (`prepare_connection`),
  `crates/towonel-node/src/hub/api/{entries,ports}.rs`,
  `crates/towonel-node/src/admin/mod.rs` (CLI defaults),
  `crates/towonel-node/src/config.rs` (trusted proxies, PROXY trust),
  `crates/towonel-node/src/lib.rs` (`edge_advertised_addresses`),
  `crates/towonel-common/src/invite.rs` (hub URL in the token),
  `crates/towonel-agent/src/config.rs`, `examples/node.env.example`,
  `Dockerfile.node`, `README.md` (raw TCP/UDP services)
- doco-cd: <https://doco.cd/latest/> (Getting-Started, Deploy-Settings
  incl. auto-discovery and dependencies, Poll-Settings, Artifact-Storage,
  App-Settings, Docker-Settings, Self-Updating) and
  <https://github.com/kimdre/doco-cd/tree/main/examples/self-updating>
- Docker: <https://docs.docker.com/engine/network/port-publishing/>,
  <https://docs.docker.com/engine/daemon/ipv6/>
- Layout modelled on
  <https://github.com/joryirving/home-ops/tree/main/docker/columbina>
