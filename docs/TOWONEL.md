# Towonel

Public traffic reaches the cluster through [towonel](https://towonel.dev/docs/),
a self-hosted TLS passthrough tunnel that routes by SNI. It replaced the
Cloudflare tunnel on 2026-12-07.

- A VPS (`hub.josefssonit.se`) runs the towonel **hub** (control plane) and
  **edge** (data plane) in one container, with Caddy in front.
- The **agent** runs in the cluster, dials out to the edge over iroh QUIC and
  forwards each connection to `envoy-external`.
- TLS is never terminated on the VPS: Envoy terminates it with the
  cert-manager wildcard. The client's real IP travels along in PROXY v2
  headers.

```text
client ──TLS :443──▶ Caddy (VPS) ──PROXY v2──▶ edge 127.0.0.1:4443
edge ══iroh QUIC, UDP 51820══ towonel-agent ──PROXY v2──▶ envoy-external:443
client ──HTTP :80───▶ Caddy: 301 to https://
hub API :8443 (Let's Encrypt via TLS-ALPN-01, routed through Caddy's :443)
```

Versions: towonel 1.16.0 (`towonel-hub-caddy` image with Caddy 2.11.4, and
the agent chart), doco-cd 0.140.0. Renovate tracks all three; move the hub
image and the agent chart together.

## Files

| Path | Purpose |
| --- | --- |
| `vps/.doco-cd.yml` | doco-cd deploy config: the `doco-cd` and `towonel` stacks |
| `vps/doco-cd/compose.yaml` | self-updating doco-cd, polls `main` every 5 min |
| `vps/towonel/compose.yaml` | Caddy + hub + edge, host networking, `data` volume |
| `vps/towonel/Caddyfile` | routing on :443 and :80, mounted over the image default |
| `vps/towonel/secret.sops.env` | `TOWONEL_HUB_TLS_ACME_EMAIL` |
| `vps/age.key` | VPS age key, **gitignored**; also in the password manager |
| `.sops.yaml` | `vps/*.sops.env` is encrypted to the cluster key and the VPS key |
| `kubernetes/apps/network/towonel-agent/` | agent chart (2 replicas) and the `external` DNSEndpoint |
| `…/towonel-agent/app/secret.sops.yaml` | invite token (`TOWONEL_INVITE_TOKEN`) |
| `kubernetes/apps/network/envoy-gateway/app/envoy.yaml` | `envoy-external` policy: optional PROXY v2, no HTTP/3 |
| `kubernetes/apps/network/cloudflare-dns/` | external-dns, DNS-only records |

## How it runs

### VPS

The container uses host networking, so iroh advertises the VPS's public
addresses to agents and Caddy sees real client addresses. Caddy routes:

| Listener | Match | Destination |
| --- | --- | --- |
| :443 | SNI `hub.josefssonit.se` | hub `127.0.0.1:8443`, raw TLS, no PROXY header |
| :443 | any other TLS | edge `127.0.0.1:4443` with PROXY v2 |
| :80 | any host | `301` to `https://{host}{uri}` |

The hub serves its API on :8443 directly; agents and the CLI use
`https://hub.josefssonit.se:8443`. The hub route on :443 exists for ACME
(see [Decisions](#decisions-and-limitations)).

The edge listens on loopback only and requires PROXY v2: it trusts any
header from loopback, so :4443 must never be reachable from outside.

Firewall (host firewall only, with host networking nothing else filters):
22/tcp, 80/tcp, 443/tcp, 8443/tcp and 51820/udp (iroh) inbound; everything
else denied.

Health: the edge serves `/health` on `127.0.0.1:9090`, the hub only
`/metrics` on `127.0.0.1:9091`. The compose healthcheck uses both, because
the image's own check (plain HTTP to :8443) can never pass once ACME is on.

doco-cd polls `main` every 5 minutes and redeploys what changed under
`vps/`. A change to the Caddyfile recreates the towonel container, which
drops the tunnel for about 5 seconds until the agents reconnect.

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
2. Set up the firewall as listed above.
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

6. Check: `docker compose ls` lists both stacks, `docker ps` shows `towonel`
   as healthy, `docker logs towonel` shows the hub certificate issued, and
   from outside `curl -fsS https://hub.josefssonit.se:8443/v1/health`
   answers `ok`.
7. Create the invite. One invite is one tenant, and hostnames cannot be
   added later:

   ```sh
   docker exec -e TOWONEL_HUB_OPERATOR_API_KEY_PATH=/data/operator.key \
     towonel towonel invite create \
     --hub-url https://hub.josefssonit.se:8443 \
     --name home-ops --hostnames 'josefssonit.se,*.josefssonit.se'
   ```

   The CLI's defaults do not fit this container: it looks for
   `operator.key` in its working directory and talks plain HTTP to
   `127.0.0.1:8443`. Pass both settings to every admin command.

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
  (`node.key`, `operator.key`, `hub_kek.key`, `invite_hash.key`, ACME
  certificates). Losing it means a new hub identity and a new invite.

  ```sh
  docker run --rm -v towonel_data:/data:ro -v /root:/backup alpine \
    tar czf /backup/towonel-data.tgz -C /data .
  ```

  Store the archive like a secret, off the VPS.
- **Updates:** merge the Renovate PRs. Hub image and doco-cd deploy through
  doco-cd within 5 minutes; the agent chart through Flux.
- **Certificate problems:** set `TOWONEL_HUB_TLS_ACME_STAGING: "true"` while
  debugging. Let's Encrypt allows 5 failed validations per hostname per
  hour; the 429 error states when to retry (`docker restart towonel`).
- **Checks:**

  ```sh
  curl -fsS https://hub.josefssonit.se:8443/v1/health
  curl -sI http://echo.josefssonit.se/x   # 301 to https, Server: Caddy
  ```

  Run them from outside the LAN, or add `--resolve` with the VPS address.

## Other sites on the VPS

Caddy owns :443. Every TLS connection goes to the edge unless its SNI
matches a site listed in the Caddyfile; those Caddy serves itself. A site
listed there wins over the agent's `*.josefssonit.se` claim.

To add a site (routing, redirect and client IP tested locally against the
1.16.0 image, with `tls internal` instead of ACME):

1. Run the site as its own stack (add it to `vps/.doco-cd.yml`), published
   on loopback only, e.g. `127.0.0.1:8080:80`.
2. Extend `vps/towonel/Caddyfile`:

   ```caddyfile
   {
   	admin off
   	# Local sites listen on loopback; layer4 hands them over with PROXY v2.
   	https_port 9443
   	auto_https disable_redirects
   	servers 127.0.0.1:9443 {
   		listener_wrappers {
   			proxy_protocol {
   				allow 127.0.0.1/32
   			}
   			tls
   		}
   	}
   	layer4 {
   		:443 {
   			@hub tls sni hub.josefssonit.se
   			route @hub {
   				proxy 127.0.0.1:8443
   			}
   			@vps tls sni blog.example.se
   			route @vps {
   				proxy {
   					upstream 127.0.0.1:9443
   					proxy_protocol v2
   				}
   			}
   			@tls tls
   			route @tls {
   				proxy {
   					upstream 127.0.0.1:4443
   					proxy_protocol v2
   				}
   			}
   		}
   	}
   }

   blog.example.se {
   	bind 127.0.0.1
   	reverse_proxy 127.0.0.1:8080
   }

   # Catch-all redirect, already in the file; it also covers local sites
   # (Caddy's own redirect would point at :9443).
   http:// {
   	redir https://{host}{uri} permanent
   }
   ```

   More sites: add their names to `@vps` and a site block each.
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

The hub answers the TLS-ALPN-01 challenge only on its own listener (:8443):
despite its name, `EdgeAlpnSolver` stores the challenge certificate in the
hub's resolver, and the edge closes any hostname without a tenant route.
Let's Encrypt validates only on :443, so with the image's default Caddyfile
(everything to the edge) issuance fails with
`urn:ietf:params:acme:error:connection`. Hence the `@hub` route, which must
stay first.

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
  `crates/towonel-agent/src/config.rs`, `examples/node.env.example`,
  `README.md` (raw TCP/UDP services)
- `towonel-hub-caddy:1.16.0` image: `/etc/caddy/Caddyfile`,
  `/usr/local/bin/entrypoint.sh`, image env, healthcheck,
  `caddy list-modules`
- doco-cd: <https://doco.cd/latest/> (Getting-Started, Deploy-Settings,
  Artifact-Storage, App-Settings, Docker-Settings) and
  <https://github.com/kimdre/doco-cd/tree/main/examples/self-updating>
