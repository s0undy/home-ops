# Replacing cloudflared with towonel

[towonel](https://towonel.dev/docs/) is a self-hosted, SNI-routing TLS
passthrough tunnel. The hub and edge run in one container on a VPS
(`hub.josefssonit.se`); the agent runs in the cluster, dials out to the edge
over iroh QUIC and forwards streams to `envoy-external`. Clients terminate TLS
on Envoy with the cert-manager wildcard, and the agent prepends PROXY v2 so
Envoy sees the real client IP.

The container is the bundled-Caddy image (`towonel-hub-caddy`): Caddy
(layer4) owns :443 and passes TLS through by SNI to the edge on
`127.0.0.1:4443` with PROXY v2, so other sites can share :443 (see
[Other sites on the VPS](#other-sites-on-the-vps)). `hub.josefssonit.se`
on :443 goes to the hub's own listener instead (see unknown 1).

```text
client ──TLS:443──▶ VPS Caddy ──PROXY v2──▶ edge 127.0.0.1:4443
edge ══iroh QUIC/UDP 51820══ towonel-agent ──▶ envoy-external:443
VPS hub :8443 (control plane, Let's Encrypt via TLS-ALPN-01)
```

Versions: towonel 1.16.0 (`towonel-hub-caddy` image with Caddy 2.11.4, and
agent chart), doco-cd 0.140.0.

Status (2026-12-07): phases 1–3 are done and external traffic goes through
towonel; Phase 4 is in progress. Verified after the cutover: public DNS
for app hosts ends at the VPS (A and AAAA, DNS only), a phone on mobile
data reached `echo` over IPv6, and Envoy saw the client's real address in
`X-Forwarded-For`.

## What is already in the repo

| Path | Purpose |
| --- | --- |
| `vps/.doco-cd.yml` | doco-cd deploy config: `doco-cd` and `towonel` stacks |
| `vps/doco-cd/compose.yaml` | self-updating doco-cd, polls `main` every 5 min |
| `vps/towonel/compose.yaml` | Caddy + hub + edge, host networking, `/data` volume |
| `vps/towonel/Caddyfile` | layer4 SNI routing on :443, mounted over the image default |
| `vps/towonel/secret.sops.env` | `TOWONEL_HUB_TLS_ACME_EMAIL` |
| `vps/age.key` | VPS age key, **gitignored**, local copy only |
| `.sops.yaml` | rule for `vps/*.sops.env`: cluster key + VPS key |
| `kubernetes/apps/network/towonel-agent/` | agent chart 1.16.0 (2 replicas) and the `external` DNSEndpoint |
| `…/towonel-agent/app/secret.sops.yaml` | invite token |
| `kubernetes/apps/network/envoy-gateway/app/envoy.yaml` | ClientTrafficPolicy split; `envoy-external` accepts optional PROXY v2 |

The Envoy change is safe to merge on its own: `optional: true` keeps
cloudflared, LAN and hairpin traffic working without a PROXY header.

## Findings

These were not settled by the docs and were checked against the source or
the live setup.

1. **Hub certificate (resolved).** The hub answers TLS-ALPN-01 only on
   its own listener (:8443); despite its name, `EdgeAlpnSolver` stores the
   challenge certificate in the hub's resolver, and the edge closes any
   hostname without a tenant route. Let's Encrypt validates only on :443,
   so with upstream's default Caddyfile issuance fails with
   `urn:ietf:params:acme:error:connection`. Our Caddyfile routes
   `hub.josefssonit.se` on :443 to `127.0.0.1:8443` (no PROXY header).
   Tested locally against Pebble with the 1.16.0 image, then confirmed on
   the VPS (Let's Encrypt production certificate).
2. **No relay (resolved).** With `TOWONEL_HUB_RELAY_URL` unset the agent
   dials the edge's advertised addresses directly; host networking makes the
   hub advertise the public IP. Both agent pods established a direct QUIC
   session from behind NAT, so none of the step 13 fallbacks are needed.
3. **`hub.josefssonit.se` vs the agent's `*.josefssonit.se` claim
   (resolved).** Caddy matches `@hub` before the edge route, so the hub's
   name never reaches the edge; hub API traffic uses :8443 directly.
4. **`TOWONEL_HUB_HEALTH_LISTEN_ADDR` (resolved).** The hub honours it and
   logs `hub health/metrics listening` on `127.0.0.1:9091`. That port only
   serves `/metrics`; the edge's `127.0.0.1:9090` serves `/health`. The
   compose healthcheck uses both.
5. **HTTP/3 (decided: off for `envoy-external`).** Possible, but not worth
   it here. From the 1.16.0 source and README:
   - The edge forwards UDP by port only (`agent.udpServices`), not by name,
     so UDP 443 on the VPS would belong to the cluster and VPS-local sites
     could not offer h3.
   - Agents may publish UDP 443 when the hub sets
     `TOWONEL_HUB_ALLOW_PRIVILEGED_PORTS=true` (`validate_listen_port` in
     `hub/api/entries.rs`); that flag opens every port below 1024 to every
     tenant. Operator reservations refuse 80 and 443 regardless
     (`EDGE_LISTENER_PORTS` in `hub/api/ports.rs`).
   - UDP services have no PROXY protocol option (`UdpServiceConfig` in
     `towonel-agent/src/config.rs`), and Envoy cannot read PROXY on a QUIC
     listener, so h3 requests would reach Envoy from the agent pod's IP.
     Browsers prefer h3 once they see `alt-svc`, so most browser traffic
     would lose its client IP.
   - QUIC datagrams would ride inside the agent↔edge QUIC tunnel, so little
     of h3's benefit survives to Envoy.
6. **IPv6.** The VPS has `2a13:7c82:110:22::/64` on `eth0`, and `hub` has a
   matching AAAA record; Caddy and the edge serve IPv6 clients with their
   real address. HostUp shows the subnet as `2a13:7c82:110::/56` with the
   gateway in block `00`, which suggests one /64 per VPS; ask HostUp before
   using other addresses. The host address ends in `::` (all-zero interface
   ID, the subnet-router anycast address); it works on a non-routing host,
   but `::1` would be tidier if IPv6 problems ever show up.

## Phase 1: hub on the VPS

1. Install Docker Engine with the compose plugin. Confirm the public IPv4 sits
   on an interface (`ip -4 addr`); host networking relies on it.
2. Firewall: allow 22/tcp, 80/tcp, 443/tcp, 8443/tcp and 51820/udp; deny
   everything else inbound. With host networking the host firewall is the
   only filter. 80/tcp only serves Caddy's HTTPS redirect (step 21).
3. Cloudflare DNS: create `hub.josefssonit.se` A and AAAA → VPS IPs
   (`64.112.124.252`, `2a13:7c82:110:22::`), **DNS only** (grey cloud).
   They are created by hand, not by external-dns.
4. Set the ACME contact, then commit and push all Phase 0/1 files:

   ```sh
   sops edit vps/towonel/secret.sops.env
   ```

5. Save `vps/age.key` in your password manager; it only exists locally.
6. Copy the key to the VPS:

   ```sh
   scp vps/age.key root@hub.josefssonit.se:/opt/doco-cd/age.key
   ```

   (create `/opt/doco-cd` first, mode 700). If doco-cd later logs a
   permission error reading `/run/secrets/sops_age_key`, the container user
   cannot read the file: loosen its mode.
7. Bootstrap doco-cd once. It creates the `doco-cd` stack from
   `vps/doco-cd/compose.yaml`, which then deploys `towonel`:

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

   Never run it again on this host. After that, changes under `vps/` deploy by
   merging to `main`.
8. Verify:
   - `docker compose ls` lists `doco-cd` and `towonel`.
   - `docker logs towonel` shows a certificate issued for the hub.
   - From outside: `curl -fsS https://hub.josefssonit.se:8443/v1/health`.

   If issuance fails, add `TOWONEL_HUB_TLS_ACME_STAGING: "true"` while
   debugging to avoid Let's Encrypt rate limits (5 failed validations per
   hostname per hour). The challenge must reach the hub: check that the
   `@hub` route in the Caddyfile comes first and names the hub's host.
   The image's own healthcheck (plain HTTP to :8443) can never pass with
   ACME on; compose overrides it with the loopback health endpoints.
9. Back up the `towonel_data` volume (`hub.db`, `node.key`, `operator.key`,
   `invite_hash.key`). Losing `node.key` forces every agent to re-trust the
   hub.
10. Create the invite (one invite = one tenant; list every hostname now, there
    is no operator command to add more later):

    ```sh
    docker exec -e TOWONEL_HUB_OPERATOR_API_KEY_PATH=/data/operator.key \
      towonel towonel invite create \
      --hub-url https://hub.josefssonit.se:8443 \
      --name home-ops --hostnames 'josefssonit.se,*.josefssonit.se'
    ```

    The CLI's defaults do not fit this container: it looks for
    `operator.key` in the working directory and talks plain HTTP to
    `127.0.0.1:8443`, which is TLS once ACME is on.

    Keep the printed `tt_inv_2_…` token for step 11.

## Phase 2: agent in the cluster, next to cloudflared

DNS still points at Cloudflare, so nothing changes for users yet.

11. Put the token in the secret:

    ```sh
    sops edit kubernetes/apps/network/towonel-agent/app/secret.sops.yaml
    ```

12. Add `./towonel-agent/ks.yaml` to `kubernetes/apps/network/kustomization.yaml`,
    commit, `just kube reconcile`.
13. Check the agent: `flux get hr -n network towonel-agent`, then its logs for
    a connected edge session. If it cannot connect, in order:
    - `disableUdpGso: true` (pod datapaths that drop offloaded UDP sends);
    - `hostNetwork: true`;
    - run an iroh relay on the VPS and set `TOWONEL_HUB_RELAY_URL`
      (see <https://towonel.dev/docs/self-hosted/relay/>; its default
      :8443 clashes with the hub, so remap it).
14. Test through the VPS without touching DNS:

    ```sh
    curl -v --resolve <app>.josefssonit.se:443:<VPS_IP> \
      https://<app>.josefssonit.se
    ```

    Expect the cert-manager wildcard certificate, a normal response, and your
    real public IP as the client address in the `envoy-external` access log
    (proves PROXY v2 works).

## Phase 3: cutover (one commit)

15. Remove `./dnsendpoint.yaml` from
    `kubernetes/apps/network/cloudflare-tunnel/app/kustomization.yaml` and
    delete the file. Add `towonel-agent/app/dnsendpoint.yaml` (and list it in
    that kustomization):

    ```yaml
    ---
    apiVersion: externaldns.k8s.io/v1alpha1
    kind: DNSEndpoint
    metadata:
      name: towonel-agent
    spec:
      endpoints:
        - dnsName: "external.${SECRET_DOMAIN}"
          recordType: CNAME
          targets: ["hub.${SECRET_DOMAIN}"]
    ```

    Every HTTPRoute record already CNAMEs to `external.${SECRET_DOMAIN}`, so
    the VPS IP lives in one hand-made record (step 3).
16. Remove `--cloudflare-proxied` from
    `kubernetes/apps/network/cloudflare-dns/app/helmrelease.yaml`. Proxied
    records would make Cloudflare terminate TLS and the PROXY header would
    carry Cloudflare's IP.
17. Commit, `just kube reconcile`, then:
    - the Cloudflare dashboard shows the records as DNS only;
    - `dig +short <app>.josefssonit.se` ends at the VPS IP;
    - test from a phone on mobile data.

Rollback: `git revert` the commit; cloudflared is still running.

## Phase 4: clean up

18. Done in the repo: `kubernetes/apps/network/cloudflare-tunnel/` and its
    line in the network kustomization are gone, so rollback to cloudflared
    is now a revert of that commit plus the cutover. Delete the tunnel in the
    Cloudflare dashboard (Zero Trust → Networks → Tunnels) once Flux has
    pruned the deployment.
19. `proxyProtocol.optional` on `envoy-external` (decided: keep `true`).
    With cloudflared gone, two kinds of client still connect without a
    PROXY header: LAN clients, because UniFi DNS answers `external.*` with
    the LoadBalancer address, and in-cluster hairpin traffic (the CoreDNS
    rewrite from `2879d17e`). Making it required would break both. The cost:
    a client that reaches Envoy directly (LAN or cluster, not the internet)
    can send its own PROXY header and claim any source address. Acceptable
    while nothing grants access by client IP.
20. HTTP/3: Envoy advertises h3, but the edge only forwards TCP 443, so
    browsers try UDP and fall back. Remove `http3: {}` from the
    `envoy-external` policy; `envoy-internal` keeps it (see finding 5).
21. HTTP → HTTPS redirect: Cloudflare used to do it; now a catch-all
    `http://` site in `vps/towonel/Caddyfile` answers every name on :80
    with a 301 to `https://{host}{uri}`. Needs 80/tcp open (step 2).
    (The edge's `TOWONEL_EDGE_HTTP_LISTEN_ADDR` could instead route :80 by
    Host header to Envoy's :80, but only to plain-HTTP origins and without
    anything gained over a redirect.)
22. Renovate (done): the dashboard lists both `vps/*/compose.yaml` files
    (default docker-compose manager) and the `towonel-agent` chart. Hub and
    doco-cd updates deploy on merge; the agent chart pins its image by
    digest. Hub image and agent chart should move together.

## Phase 5 (separate): move DNS to HostUp

23. Create `hub.josefssonit.se` at HostUp by hand, like step 3.
24. `hostup-dns`: drop the test-only `--default-targets` and
    `--force-default-targets` args, add `./hostup-dns/ks.yaml` back to the
    network kustomization, remove `cloudflare-dns`.
25. cert-manager's DNS01 solver uses the Cloudflare API
    (`kubernetes/apps/cert-manager/cert-manager/app/clusterissuer.yaml`); move
    it to a HostUp-capable solver before switching nameservers.
26. Switch the nameservers at the registrar.

## Other sites on the VPS

Caddy in the towonel container owns :443. Every TLS connection goes to the
edge unless its SNI matches a site listed in the Caddyfile; those Caddy
serves itself. A site listed there wins over the agent's `*.josefssonit.se`
claim. Changing the Caddyfile recreates the container, which briefly drops
the tunnel.

To add a site (the routing, redirect and client IP below were tested
locally against the 1.16.0 image, with `tls internal` instead of ACME):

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
3. Point the site's DNS at the VPS by hand. 80/tcp is already open for
   the redirect (and HTTP-01).
4. Check: `caddy validate` passes (run it from the image with the file
   mounted), the site serves a Let's Encrypt certificate, and a cluster
   hostname still reaches Envoy.

Mail does not need :443: SMTP (25/465/587) and IMAP (993) get their own
firewall rules; only webmail, admin UI, autoconfig or MTA-STS go through
Caddy as sites. Before choosing the VPS for mail, confirm outbound port 25
is open and reverse DNS (PTR) can be set.

## What changes compared to Cloudflare

No Cloudflare WAF, DDoS protection, caching or Access in front of the apps:
Envoy and the VPS are directly exposed.

## Sources

- <https://towonel.dev/docs/> (architecture, hub/docker, agent/kubernetes,
  agent/docker, relay, reverse-proxy, operations, tls-modes, tcp-udp)
- towonel source: <https://codeberg.org/towonel/towonel> (`Dockerfile.node`,
  `deploy/hub-caddy/`, `crates/towonel-node/src/hub/acme.rs`)
- `towonel-hub-caddy:1.16.0` image contents: `/etc/caddy/Caddyfile`,
  `/usr/local/bin/entrypoint.sh`, image env (edge on `127.0.0.1:4443`, PROXY
  v2), healthcheck, `caddy list-modules`
- towonel v1.16.0 source (mirror of record:
  <https://git.ow-ops.eu/towonel/towonel>):
  `crates/towonel-node/src/hub/acme.rs` (`EdgeAlpnSolver`), `crates/towonel-node/src/edge/mod.rs`
  (`prepare_connection`), `crates/towonel-node/src/hub/api/{entries,ports}.rs`,
  `crates/towonel-node/src/admin/mod.rs` (CLI defaults),
  `crates/towonel-agent/src/config.rs`, `examples/node.env.example`,
  `README.md` (raw TCP/UDP services)
- doco-cd: <https://doco.cd/latest/> (Getting-Started, Poll-Settings,
  Deploy-Settings, Advanced/Encryption, Advanced/Self-Updating) and
  <https://github.com/kimdre/doco-cd/tree/main/examples/self-updating>
