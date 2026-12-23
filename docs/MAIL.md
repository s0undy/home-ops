# Mail

[Stalwart](https://stalw.art) on the VPS serves mail for `josefssonit.se` as
`mail.josefssonit.se`: SMTP, IMAP, JMAP, CalDAV/CardDAV and the web admin.
It is a stack like the others under `vps/`, see [TOWONEL.md](TOWONEL.md).

```text
other servers ──SMTP :25──────────────▶ stalwart:25
mail clients ──TLS :465, :993─────────▶ stalwart:465, :993
browsers ──TLS :443──▶ Caddy (by SNI) ──PROXY v2──▶ stalwart:443
you ──SSH tunnel──▶ 127.0.0.1:8080 ───▶ stalwart:8080 (setup, recovery)
```

- **Mail ports are published by Stalwart itself.** Client addresses survive,
  and redeploying Caddy does not interrupt mail.
- **HTTPS passes through Caddy unterminated.** Stalwart obtains its own
  Let's Encrypt certificate with TLS-ALPN-01, which also covers SMTP and
  IMAP. Nothing is copied from Caddy.
- **Only the `https` listener trusts PROXY headers.** Trusting the `edge`
  subnets for all listeners would drop direct connections from them.
- **No POP3, ManageSieve or 587.** Clients submit on 465.

## Files

| Path | Purpose |
| --- | --- |
| `vps/stalwart/compose.yaml` | the server, its volumes and published ports |
| `vps/stalwart/.doco-cd.yml` | deploy after caddy, which owns the `edge` network |
| `vps/caddy/Caddyfile` | the `@mail` route: the five names below |

Everything else (accounts, listeners, DKIM keys, certificates, mail) is in
Stalwart's database in the `stalwart_data` volume, **not in Git**.
`stalwart_etc` holds `config.json`, which points at the database.

## Setting it up

### 1. HostUp and DNS

1. Request [outbound port 25](https://hostup.se/en/support/open-port-25/)
   for the IPv4 address. IPv6 is never blocked.
2. Create by hand, DNS only: `mail` A `64.112.124.252` and AAAA
   `2a13:7c82:110:22::`, and CNAMEs to `mail.josefssonit.se` for `mta-sts`,
   `autoconfig`, `autodiscover` and `ua-auto-config`. The certificate covers
   all five, and one name that does not resolve fails the whole order.
3. Set [PTR](https://hostup.se/en/support/reverse-dns-ptr/) to
   `mail.josefssonit.se` on both addresses. If IPv6 cannot have one, set
   `ipLookupStrategy` to `v4Only` on the `mx` route (Settings › MTA ›
   Outbound › Routes).
4. Allow 25, 465 and 993 in ufw, and in HostUp's firewall if it is active.

### 2. Wizard

Merge the stack, then open a tunnel and read the temporary password:

```sh
ssh root@hub.josefssonit.se "docker logs stalwart 2>&1 | grep -A8 'bootstrap mode'"
ssh -L 8080:127.0.0.1:8080 root@hub.josefssonit.se
```

Sign in at <http://127.0.0.1:8080/admin> and choose:

| Screen | Value |
| --- | --- |
| Hostname, domain | `mail.josefssonit.se`, `josefssonit.se` |
| Obtain TLS certificate | **off**, it is enabled in step 3 |
| Generate signing keys | on |
| Storage, directory | defaults (RocksDB, internal) |
| Logging | Console, no ANSI colors |
| DNS | Manual (HostUp is not supported) |

Store the `admin@josefssonit.se` password, which is shown once, then run
`docker restart stalwart` on the VPS.

The certificate waits because orders fail until step 3 is done, and Stalwart
retries after 1, 2, 4… minutes while Let's Encrypt allows 5 failures per
hostname per hour.

### 3. PROXY trust and certificate

Install the CLI with `brew install stalwartlabs/tap/stalwart-cli` and keep the
tunnel open. In fish:

```fish
set -gx STALWART_URL http://127.0.0.1:8080
set -gx STALWART_USER admin@josefssonit.se
read -sgx STALWART_PASSWORD

stalwart-cli query NetworkListener   # note the id of https
stalwart-cli update NetworkListener <https-id> --field \
    'overrideProxyTrustedNetworks={"10.250.0.0/24":true,"fd00:ed9e::/64":true}'

# Auto-ban must never block Caddy.
stalwart-cli create AllowedIp --field address=10.250.0.0/24 \
    --field 'reason=edge network'
stalwart-cli create AllowedIp --field address=fd00:ed9e::/64 \
    --field 'reason=edge network'
```

Run `docker restart stalwart`: listeners change only at a restart. Check that
`curl -k https://mail.josefssonit.se/healthz/live` answers `OK`, then enable
the certificate:

```fish
stalwart-cli create AcmeProvider --json '{"description":"Let\'s Encrypt","directory":"https://acme-v02.api.letsencrypt.org/directory","challengeType":"TlsAlpn01","contact":{"postmaster@josefssonit.se":true}}'
stalwart-cli query Domain            # note the id of the domain
stalwart-cli update Domain <domain-id> --field \
    'certificateManagement={"@type":"Automatic","acmeProviderId":"<provider-id>"}'
```

`docker logs stalwart` shows `acme.order-completed`, and
<https://mail.josefssonit.se/admin> opens without a warning.

### 4. Mailbox and cleanup

1. Create a user account for daily mail, separate from the admin account,
   with `postmaster` as an alias: DMARC and TLS reports go there.
2. Stop offering what is not published:

   ```fish
   stalwart-cli update SystemSettings --field services/pop3=null
   stalwart-cli update SystemSettings --field services/managesieve=null
   stalwart-cli delete NetworkListener --ids <pop3s-id>,<sieve-id>,<http-id>
   ```

3. Run `docker restart stalwart`. From here on the CLI uses
   `STALWART_URL=https://mail.josefssonit.se`, and 8080 answers only in
   recovery mode.

### 5. Mail records

Take the zone file **after** the last restart (domain menu › View Zone File),
since it follows the settings above. Add its records in HostUp by hand,
except:

- **CAA:** it admits only Stalwart's ACME account, so cert-manager and Caddy
  could no longer get certificates for the domain.
- **TLSA:** each one must be replaced when a certificate's key changes, and
  a stale one makes DANE-aware servers refuse to deliver.

### 6. Check

- `dig +short -x 64.112.124.252` returns `mail.josefssonit.se.`
- Mail to and from Gmail arrives; "Show original" reports SPF, DKIM and DMARC
  as `PASS`.
- `docker logs stalwart` shows real client addresses, over IPv6 too, never
  `10.250.0.x`.
- The blog, the hub and a cluster hostname still answer on :443.

After a few weeks without failures in the TLS reports, set MTA-STS to
`enforce` and update its `_mta-sts` record.

## Operations

- **Backup:** none yet. Losing the VPS or `stalwart_data` loses all mail.
  Stalwart can back itself up to a directory or S3 while running
  (<https://stalw.art/docs/management/backup/>); copying the files of a
  running server is not a backup.
- **Updates:** Renovate opens a PR per release; read the release notes. Any
  1.x installs over an older one, but going back is not supported.
- **DKIM:** keys do not rotate with manual DNS.
- **Banned address:** clients see closed connections. Bans are permanent by
  default; delete the entry under Settings › Security › Blocked IPs and run
  `stalwart-cli create Action/ReloadBlockedIps`.
- **DNSSEC warning at start:** if the log says that the resolver cannot
  validate DNSSEC, Stalwart skips DANE for outgoing mail. Delivery works.
- **Locked out:** start the server in recovery mode by hand, with the stack
  stopped, and use the tunnel. No mail is served meanwhile:

  ```sh
  docker stop stalwart
  docker run --rm --name stalwart-recovery -p 127.0.0.1:8080:8080 \
    -v stalwart_etc:/etc/stalwart -v stalwart_data:/var/lib/stalwart \
    -e STALWART_RECOVERY_MODE=1 -e STALWART_RECOVERY_ADMIN=admin:<password> \
    <image from compose.yaml>
  docker start stalwart   # after stopping the recovery container
  ```

- **Removing it:** delete the MX record first, then the stack. doco-cd keeps
  the volumes.

## Sources

- Stalwart: <https://stalw.art/docs/install/platform/docker/>,
  <https://stalw.art/docs/install/security/>,
  <https://stalw.art/docs/server/reverse-proxy/>,
  <https://stalw.art/docs/server/reverse-proxy/proxy-protocol/>,
  <https://stalw.art/docs/server/tls/acme/configuration/>,
  <https://stalw.art/docs/server/dns/records/>
- HostUp: <https://hostup.se/en/support/open-port-25/>,
  <https://hostup.se/en/support/reverse-dns-ptr/>,
  <https://hostup.se/en/support/vps-firewall/>
