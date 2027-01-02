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
| `vps/*/.doco-cd.yml` | per-stack overrides: doco-cd's timeout, `depends_on`, the blog's `force_image_pull` |
| `vps/doco-cd/compose.yaml` | self-updating doco-cd, polls `main` every 5 min |
| `vps/caddy/compose.yaml` | Caddy on :80, :443 and :8443; creates the `edge` network |
| `vps/caddy/Caddyfile` | routing on :443, the hub and blog sites and the :80 redirect |
| `vps/caddy/secret.sops.env` | `ACME_EMAIL` |
| `vps/towonel/compose.yaml` | hub + edge on the `edge` network, `data` volume |
| `vps/blog/compose.yaml` | the blog and Anubis on the `edge` network, see [Blog](#blog) |
| `vps/blog/policy.yaml` | Anubis bot policy |
| `vps/stalwart/compose.yaml` | the mail server on the `edge` network, see [MAIL.md](MAIL.md) |
| `vps/talk/` | media for Nextcloud Talk, see [TALK.md](TALK.md) |
| `vps/vlagent/compose.yaml` | sends the logs to the cluster, see [Logs](#logs) |
| `vps/vmagent/compose.yaml` | sends the metrics to the cluster, see [Metrics](#metrics) |
| `vps/vmagent/scrape.yaml` | what vmagent collects |
| `vps/vmagent/otelcol.yaml` | which container metrics are read from Docker |
| `vps/crowdsec/compose.yaml` | CrowdSec and its firewall bouncer, see [CrowdSec](#crowdsec) |
| `vps/crowdsec/acquis.yaml` | the log files CrowdSec reads |
| `vps/crowdsec/bouncer.yaml` | the firewall chains the bouncer blocks in |
| `vps/crowdsec/secret.sops.env` | the bouncer's API key (`BOUNCER_KEY_firewall`) |
| `vps/age.key` | VPS age key, **gitignored**; also in the password manager |
| `.sops.yaml` | `vps/*.sops.env` is encrypted to the cluster key and the VPS key |
| `kubernetes/apps/network/towonel-agent/` | agent chart (2 replicas) and the `external` DNSEndpoint |
| `…/towonel-agent/app/secret.sops.yaml` | invite token (`TOWONEL_INVITE_TOKEN`) |
| `kubernetes/apps/o11y/vps-logs/` | receives the logs and metrics from the VPS |
| `kubernetes/apps/network/envoy-gateway/app/envoy.yaml` | `envoy-external` policy: optional PROXY v2, no HTTP/3 |
| `kubernetes/apps/network/hostup-dns/` | external-dns, DNS-only records (see [HOSTUP.md](HOSTUP.md)) |

## How it runs

### VPS

Seven stacks share the `edge` bridge network (`10.250.0.0/24` and
`fd00:ed9e::/64`), which the caddy stack creates. Caddy publishes 80, 443 and
8443/tcp, towonel only 51820/udp for iroh, Stalwart the mail ports 25, 465 and
993/tcp (plus 8080 on loopback), and the talk stack 443/udp. vlagent and vmagent
publish nothing. Janus is on the internal `media` network (`10.250.2.0/24`).
CrowdSec has a network of its own and 8088 on loopback, for its bouncer on the
host's network. vmagent's exporters are on the internal `metrics` network
(`10.250.1.0/24`). Caddy routes:

| Listener | Match | Destination |
| --- | --- | --- |
| :443 | SNI `hub`, `www` or `talk-media` under `josefssonit.se`, or `josefssonit.se` itself | Caddy's own :8443 with PROXY v2 |
| :443 | SNI `mail`, `mta-sts`, `autoconfig`, `autodiscover` or `ua-auto-config` under `josefssonit.se` | `stalwart:443` with PROXY v2, TLS not terminated |
| :443 | SNI `turn.josefssonit.se` | TLS terminated, then `coturn:3478` over TCP |
| :443 | any other TLS | edge `towonel:4443` with PROXY v2 |
| :8443 | `hub.josefssonit.se` | TLS terminated, then hub `towonel:8443` over HTTP |
| :8443 | `josefssonit.se` | TLS terminated, then `anubis:8080` over HTTP, which proxies to `blog:8080` |
| :8443 | `www.josefssonit.se` | `301` to `https://josefssonit.se{uri}` |
| :8443 | `talk-media.josefssonit.se` | TLS terminated, then `signaling-proxy:9090` over HTTP |
| :80 | any host | `301` to `https://{host}{uri}`; ACME HTTP-01 first |

Agents use `https://hub.josefssonit.se:8443`: the URL is baked into the
invite token (see [Hub on :8443](#hub-on-8443)). Caddy holds the hub's
Let's Encrypt certificate; the hub runs without TLS (no
`TOWONEL_HUB_TLS_ACME_EMAIL`) and takes the client address from
`X-Forwarded-For` because the `edge` subnets are listed in
`TOWONEL_HUB_TRUSTED_PROXIES`. Its rate limit is per client address, so
that list must keep matching the network.

The edge requires PROXY v2 from the `edge` subnets
(`TOWONEL_EDGE_PROXY_PROTOCOL_TRUSTED`); :4443 is not published.

The network has IPv6 so that Docker NATs published ports over IPv6 too. On
an IPv4-only network, Docker maps the host's IPv6 ports to the container's
IPv4 address, and IPv6 clients would lose their address.

Firewall (ufw): 22/tcp, 80/tcp, 443/tcp, 8443/tcp, 25/tcp, 465/tcp, 993/tcp
(mail), 443/udp (Talk) and 51820/udp (iroh) inbound, and 9100/tcp from `10.250.1.0/24` to
`10.250.1.1` (see [Metrics](#metrics)); everything else denied. ufw filters
only traffic to the host itself: Docker DNATs published ports to the
containers and accepts them in its own forward rules, so a published port is
open whatever ufw says. Publish nothing beyond the ports above.

Health: the edge serves `/health` on `127.0.0.1:9090`, the hub `/v1/health`
on :8443 (plain HTTP). The compose healthcheck uses both; the image's own
check speaks HTTPS and would fail.

doco-cd polls `main` every 5 minutes and redeploys what changed under
`vps/`. It finds the stacks by directory (`auto_discovery`) and removes a
stack whose directory is deleted, keeping its volumes. towonel deploys after
caddy (`depends_on`). A change to the Caddyfile recreates only Caddy, and a
new towonel image only towonel; either drops the tunnel for a few seconds
until the agents reconnect.

### DNS

- `hub.josefssonit.se`: A `95.141.241.146` and AAAA `2a13:7c81:fff::166`,
  created by hand in Hostup, **DNS only**.
- `josefssonit.se` and `www.josefssonit.se`: A and AAAA to the same
  addresses, also by hand and DNS only.
- The mail records, also by hand; see [MAIL.md](MAIL.md).
- `turn` and `talk-media`, also by hand; see [TALK.md](TALK.md).
- `external.${SECRET_DOMAIN}`: CNAME to `hub`, from the DNSEndpoint in
  `towonel-agent/app/dnsendpoint.yaml`.
- Every HTTPRoute on `envoy-external` gets a CNAME to `external`. All
  records are DNS only: a proxied record would make Hostup's CDN terminate
  TLS and the PROXY header would carry the CDN's IP.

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
2. Set up ufw as listed above. Leave Docker's `ip6tables` setting at its
   default (on); step 6 checks it.
3. Create the hub's A and AAAA records in Hostup (DNS only).
4. Copy the VPS age key:

   ```sh
   ssh root@hub.josefssonit.se 'install -d -m 700 /opt/doco-cd'
   scp vps/age.key root@hub.josefssonit.se:/opt/doco-cd/age.key
   ```

   If doco-cd logs a permission error reading `/run/secrets/sops_age_key`,
   loosen the file's mode (`chmod 644`).
5. Bootstrap doco-cd once. It deploys every stack under `vps/` (`caddy`,
   then `blog`, `stalwart`, `talk`, `towonel`, `vlagent` and `vmagent`; `crowdsec`
   waits for nothing) and the `doco-cd` stack that keeps itself up to date
   from then on; never run it again on the same host:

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

6. Check:
   - `docker compose ls` lists `blog`, `caddy`, `crowdsec`, `doco-cd`,
     `stalwart`, `talk`, `towonel`, `vlagent` and `vmagent`, and `docker ps` shows
     `crowdsec`, `docker-proxy` and `towonel` as healthy.
   - `docker logs caddy` shows `certificate obtained successfully` for
     `hub.josefssonit.se`.
   - `ip6tables -t nat -S DOCKER` has DNAT rules for ports 80, 443, 8443
     and 51820 to `fd00:ed9e::` addresses. Without them, IPv6 clients go
     through docker-proxy and lose their address.
   - From outside, `curl -fsS https://hub.josefssonit.se:8443/v1/health`
     answers `"status":"ok"`.
7. Create the invite. One invite is one tenant; more hostnames can be added
   later with `towonel invite add-hostnames --id <invite-id>`:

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
   curl -s --resolve echo.josefssonit.se:443:95.141.241.146 \
     https://echo.josefssonit.se/ | jq '.headers["X-Forwarded-For"]'
   ```

   Expect the wildcard certificate and your public IP. Repeat over IPv6
   from a host that has it (`curl -6`, address
   `[2a13:7c81:fff::166]`), or open the site on a phone on mobile data:
   Envoy's access log (`downstream_remote_address`) should show the
   client's own IPv6 address, never `10.250.0.1` or `fd00:ed9e::1`.

If an agent cannot connect, try in order: `disableUdpGso: true` (pod
datapaths that drop offloaded UDP sends), `hostNetwork: true`, then an iroh
relay on the VPS with `TOWONEL_HUB_RELAY_URL`
(<https://towonel.dev/docs/self-hosted/relay/>; its default :8443 clashes
with Caddy's hub port, so remap it).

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
  doco-cd within 5 minutes; the agent chart through Flux. To deploy at once
  (the container's name changes with every self-update):

  ```sh
  docker kill --signal=HUP \
    $(docker ps -qf label=com.docker.compose.project=doco-cd)
  ```

- **Admin commands:** run them in the towonel container with the operator
  key path:

  ```sh
  docker exec -e TOWONEL_HUB_OPERATOR_API_KEY_PATH=/data/operator.key \
    towonel towonel invite list
  ```

- **Certificate problems:** `docker logs caddy`. For testing, add
  `acme_ca https://acme-staging-v02.api.letsencrypt.org/directory` to the
  Caddyfile's global block. Let's Encrypt allows 5 failed validations per
  hostname per hour.
- **Checks:**

  ```sh
  curl -fsS https://hub.josefssonit.se:8443/v1/health
  curl -fsS https://hub.josefssonit.se/v1/health   # via :443
  curl -sI --resolve echo.josefssonit.se:80:95.141.241.146 \
    http://echo.josefssonit.se/x   # 301 to https, Server: Caddy
  ```

  On the LAN, UniFi DNS sends cluster hostnames straight to Envoy, so keep
  `--resolve` for them; `hub` resolves to the VPS everywhere.

## Other sites on the VPS

Caddy owns :443. Every TLS connection goes to the edge unless its SNI
matches a name in `@local`, which Caddy serves itself, or in `@mail`, which
goes to Stalwart. A site listed there wins over the agent's
`*.josefssonit.se` claim.

To add a site:

1. Create `vps/<site>/compose.yaml` with no published ports, joining the
   network like towonel does (`name: edge`, `external: true`), and a
   `vps/<site>/.doco-cd.yml` with `depends_on: [caddy]`. Auto-discovery
   picks it up.
2. Extend `vps/caddy/Caddyfile`: add the name to `@local` and a site
   block:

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

### Blog

`josefssonit.se` is a static Hugo site. Its repo, `s0undy/josefssonit.se`,
builds the site and pushes it as a public image to `ghcr.io`, tagged `main`
and `sha-<commit>`. No credentials are involved on the VPS, and nothing
needs a commit here.

- **Deploy:** `force_image_pull` makes doco-cd compare the digest of `main`
  with the registry on every poll, so a push is live about 5 minutes after
  its workflow finishes. Do not pin a digest: it would stop the updates.
- **Roll back:** set the tag in `vps/blog/compose.yaml` to a `sha-<commit>`
  one; set it back to `main` to follow the blog again.

[Anubis](https://anubis.techaro.lol/) sits between Caddy and the blog and
makes browsers solve a small challenge before the first page. It also denies
known AI crawlers.

- **Policy:** `vps/blog/policy.yaml` adds to Anubis's default one. Feeds,
  `robots.txt` and the sitemap are never challenged. Clients that do not look
  like a browser, such as `curl`, pass unless a rule denies them.
- **Restarts:** Anubis creates a new signing key on every start, so visitors
  solve the challenge again.
- **Bypass:** if Anubis misbehaves, point `josefssonit.se` in
  `vps/caddy/Caddyfile` back at `blog:8080`.

### Mail

Stalwart publishes SMTP and IMAP itself and takes only HTTPS from Caddy, as
TLS passthrough (`@mail`) rather than as a site. See [MAIL.md](MAIL.md).

## Logs

vlagent on the VPS sends the output of every container, `auth.log` and
`ufw.log` to VictoriaLogs, where they are kept for 90 days.

```text
log files ──▶ vlagent ──▶ towonel:8427 ══iroh QUIC══▶ towonel-agent
          ──▶ vmauth-vps-logs:8427 ──▶ vlsingle
```

- **Not public.** The agent asks the edge to open port 8427
  (`agent.tcpServices`), which it does inside the towonel container. Only the
  `edge` network reaches it, as long as `vps/towonel/compose.yaml` does not
  publish it.
- **Write only.** VMAuth accepts one token and one path, `/insert/native`, and
  sets `source=vps` on every line. Whoever takes over the VPS can add lines but
  not read, change or delete any.
- **Outages.** vlagent keeps up to 2 GiB on disk and sends it later. It does not
  retry what is answered with 400 or 404. The alerts `VpsLogsMissing` and
  `VictoriaLogsRejectsLogs` cover both cases.
- **No Docker socket.** vlagent reads Docker's log files, read-only. Docker does
  not promise to keep their location or format.

In Grafana, select a container by its `tag` logging option, or a host log by
`app`:

```text
{hostname="jit-vps",attrs.tag="caddy"} | unpack_json
{hostname="jit-vps",app="auth"} "Failed password"
```

- Give every new container a `tag`, or only its ID tells its lines apart.
- Lines from `auth.log` and `ufw.log` carry the time they were read. Those
  already in the files at the first start all get that moment.
- Caddy and the blog write no access logs.

To change the token, put the same value in `vps/vlagent/secret.sops.env`
(`remoteWrite_bearerToken`) and
`kubernetes/apps/o11y/vps-logs/app/secret.sops.yaml` (`token`) with
`sops edit`. Lines wait on the VPS until both sides have it.

## Metrics

vmagent on the VPS collects CPU, memory, disk and network for the host, and the
same for each container, every 30 seconds. It sends them the same way as the
logs.

```text
node-exporter (host) ───────────────────┐
Docker ──▶ docker-proxy ──▶ otelcol ────┴▶ vmagent ──▶ towonel:8427
  ══iroh QUIC══▶ towonel-agent ──▶ vmauth-vps-logs:8427 ──▶ vmsingle
```

- **Not public.** No ports are published. otelcol is only on the `metrics`
  network. node-exporter uses the host's network and listens on `10.250.1.1`,
  the host's address on `metrics`, which ufw opens to that network alone:

  ```sh
  ufw allow from 10.250.1.0/24 to 10.250.1.1 port 9100 proto tcp
  ```

- **Write only.** The token is for `/api/v1/write` and nothing else, and VMAuth
  sets `source=vps` on every series. Whoever takes over the VPS can add series
  under any job name, but not read any.
- **Docker socket.** Access to it amounts to root on the host, so only
  docker-proxy has it. It passes on only the read requests otelcol needs. One of
  them shows the environment of every container, secrets included, so otelcol is
  on a network without internet access.
- **Why not cAdvisor.** With Docker's `overlayfs` storage driver it also needs
  containerd's socket, which docker-proxy cannot filter.
- **Outages.** vmagent keeps up to 1 GiB on disk and sends it later.
- **Left out:** the disk space each container uses. Disk I/O is there.

The jobs are `vps-node`, `vps-docker` and `vps-vmagent`, all with
`instance="jit-vps"`. In `vps-docker`, `container_name` tells the containers
apart. `container_memory_percent_ratio` and `container_cpu_utilization_ratio`
are percentages, despite their names.

In Grafana, the containers are in *VPS containers*. The host is in *Node Exporter
Full*, under the job `vps-node`. The alerts are in
`kubernetes/apps/o11y/vps-logs/app/prometheusrule.yaml`.

- otelcol's Docker receiver is still in alpha, so an update may rename metrics.
  Read its release notes before merging one: alerts on a renamed metric go quiet.
- `VpsContainerMissing` also fires when a container is removed on purpose, and
  resolves within an hour.

To change the token, put the same value in `vps/vmagent/secret.sops.env`
(`remoteWrite_bearerToken`) and
`kubernetes/apps/o11y/vps-logs/app/secret.sops.yaml` (`metrics-token`) with
`sops edit`.

## RustFS

Containers on the `edge` network reach the S3 API of [RustFS](RUSTFS.md) on the
NAS at `https://horrea-10.josefssonit.se:30292`. It is meant for the mail
backups, see [#1582](https://github.com/s0undy/home-ops/issues/1582).

```text
container ──TLS──▶ towonel:30292 ══iroh QUIC══▶ towonel-agent
          ──▶ horrea-10:30292
```

- **The name leads to towonel.** It is an alias in `vps/towonel/compose.yaml`,
  so that the certificate matches. TLS ends at RustFS.
- **Not public.** As with the logs, only the `edge` network reaches the port, as
  long as it is not published.
- **The whole API is reachable,** including the admin functions, from every
  container on that network. Only RustFS's own users and policies protect it, so
  install its security fixes within a few days. The console is not in the
  tunnel.

## CrowdSec

[CrowdSec](https://docs.crowdsec.net/) reads `auth.log` and `ufw.log` and
bans addresses for SSH password guessing and port scans, for 4 hours by
default. The
[firewall bouncer](https://docs.crowdsec.net/u/bouncers/firewall/) drops
everything from a banned address, over IPv4 and IPv6.

- **It covers every port,** including the published ones that bypass ufw: the
  bouncer blocks in both `INPUT` and Docker's `DOCKER-USER` chain. That means
  SSH, mail, the tunnel and all sites and cluster apps behind it.
- **Mail can be lost quietly.** A mail server on the blocklist cannot connect,
  and Stalwart logs nothing. Mail to a banned server does not get through
  either.
- **If CrowdSec stops,** the bans in place stay until they expire. If the
  bouncer stops, nothing is blocked.
- **It shares what it sees.** The address and the kind of each attack go to
  CrowdSec, which sends its
  [community blocklist](https://docs.crowdsec.net/docs/central_api/community_blocklist)
  in return. `DISABLE_ONLINE_API: "true"` turns off both.
- **Stalwart is not covered.** It bans by itself, see
  [MAIL.md](MAIL.md#automatic-bans).
- **Rules** update when the container restarts.

On the VPS:

```sh
docker exec crowdsec cscli metrics show acquisition   # lines read and parsed
docker exec crowdsec cscli alerts list                # what was detected
docker exec crowdsec cscli decisions list             # own bans
docker exec crowdsec cscli decisions list -a          # with the blocklist
docker exec crowdsec cscli decisions list --ip <address>   # is it banned?
docker exec crowdsec cscli decisions delete --ip <address>
docker exec crowdsec cscli metrics show bouncers      # what was dropped
docker stop crowdsec-bouncer                          # block nothing
```

- **Locked out:** run the last command from HostUp's console, or connect from
  another address.
- **Changing the key:** CrowdSec keeps the old one until it is deleted. After
  `sops edit vps/crowdsec/secret.sops.env` is deployed, run
  `docker exec crowdsec cscli bouncers delete firewall` and
  `docker restart crowdsec crowdsec-bouncer`.

### Allowlist

Addresses on the
[allowlist](https://docs.crowdsec.net/docs/local_api/centralized_allowlists)
are never banned, not even by the blocklist. The home connection must be on it:
SSH and the towonel agents come from there, so a ban would take down every
cluster app. Its IPv6 prefix has changed before, so a single /64 is not enough.
Let's Encrypt is on it too: the community blocklist had one of its outbound
servers, and it must reach the VPS to renew certificates. It
[does not publish](https://letsencrypt.org/docs/faq/) the addresses it uses, so
if a renewal fails, check the blocklist first.

The lists are in the `crowdsec_data` volume, not in Git. After rebuilding the
VPS, fill them right away:

```sh
docker exec crowdsec cscli allowlists create home -d 'home connection'
docker exec crowdsec cscli allowlists add home <IPv4 address> <IPv6 range>
docker exec crowdsec cscli allowlists create letsencrypt \
  -d 'certificate validation'
docker exec crowdsec cscli allowlists add letsencrypt 23.178.112.0/24
docker exec crowdsec cscli allowlists check <address>
```

## Decisions and limitations

### Hub certificate

Caddy, not the hub, obtains the certificate: with the hub's own ACME
(TLS-ALPN-01) the challenge is answered only on the hub's listener, so
Caddy had to pass hub traffic through raw and the image's healthcheck could
never pass. Caddy can answer HTTP-01 on :80 and TLS-ALPN-01 on :443 (the
`@local` route, which must stay before `@tls`).

### Hub on :8443

The invite token carries `https://hub.josefssonit.se:8443`, and agents
redeem it on every start, so Caddy keeps serving the hub on :8443. The hub
already answers on :443. The hub refuses a second invite for hostnames a
tenant already owns, so closing :8443 means a short outage:

1. Set `TOWONEL_HUB_PUBLIC_URL` to `https://hub.josefssonit.se` and let
   doco-cd deploy it (new invites carry the new URL).
2. `towonel invite revoke --id <old-invite-id>` (from `invite list`); this
   removes the tenant and its routes, and the tunnel stops.
3. Create the new invite with the same hostnames, put the token in the
   agent's secret and reconcile ([Connecting the agent](#connecting-the-agent)).
4. Remove `8443` from `vps/caddy/compose.yaml` and the ufw rules.

### Shared `edge` network

Caddy and towonel run on a user-defined bridge rather than host networking,
so each image updates on its own and only the listed ports are published.
The caddy stack owns the network; towonel joins it as `external` and
deploys after it. The subnets are fixed because towonel trusts them for
PROXY headers and `X-Forwarded-For`: changing them means editing both
compose files and recreating the network with both stacks down. iroh needs
no public IP setting: agents dial the host in
`TOWONEL_EDGE_ADVERTISED_ADDRESSES` on UDP 51820.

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

- coturn has UDP 443 on the VPS, see [TALK.md](TALK.md).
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

Caddy redirects every name to HTTPS. The edge's
`TOWONEL_EDGE_HTTP_LISTEN_ADDR` could instead route :80 by Host header to
Envoy's :80, with nothing gained over a redirect.

### IPv6

The VPS has `2a13:7c81:fff::166`; ask HostUp before using other addresses.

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
  `crates/towonel-node/src/hub/api/invites.rs` (hostname conflicts),
  `crates/towonel-agent/src/config.rs`, `examples/node.env.example`,
  `Dockerfile.node`, `README.md` (raw TCP/UDP services, managing tenants
  and invites)
- doco-cd: <https://doco.cd/latest/> (Getting-Started, Deploy-Settings
  incl. auto-discovery and dependencies, Poll-Settings, Artifact-Storage,
  App-Settings, Docker-Settings, Self-Updating) and
  <https://github.com/kimdre/doco-cd/tree/main/examples/self-updating>
- Docker: <https://docs.docker.com/engine/network/port-publishing/>,
  <https://docs.docker.com/engine/daemon/ipv6/>
- Layout modelled on
  <https://github.com/joryirving/home-ops/tree/main/docker/columbina>
