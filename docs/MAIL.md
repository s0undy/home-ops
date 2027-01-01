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
- **Stalwart resolves names through its own Unbound.** Blocklists such as
  Spamhaus refuse queries from public resolvers. If Unbound is down, Docker
  falls back to 1.1.1.1 after a few seconds: mail still flows, but the
  blocklists do not count.

## Files

| Path | Purpose |
| --- | --- |
| `vps/stalwart/compose.yaml` | the server, its volumes and published ports, and Unbound |
| `vps/stalwart/.doco-cd.yml` | deploy after caddy, which owns the `edge` network |
| `vps/caddy/Caddyfile` | the `@mail` route: the five names below |
| `kubernetes/apps/o11y/stalwart/` | scraping, alerts and dashboard, see [Metrics](#metrics) |

Everything else (accounts, listeners, DKIM keys, certificates, mail) is in
Stalwart's database in the `stalwart_data` volume, **not in Git**.
`stalwart_etc` holds `config.json`, which points at the database.

## Setting it up

### 1. HostUp and DNS

1. Request [outbound port 25](https://hostup.se/en/support/open-port-25/)
   for the IPv4 address. IPv6 is never blocked. Test it as described under
   [Outbound port 25](#outbound-port-25).
2. Create by hand, DNS only: `mail` A `95.141.241.146` and AAAA
   `2a13:7c81:fff::166`, and CNAMEs to `mail.josefssonit.se` for `mta-sts`,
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

set https (stalwart-cli query NetworkListener --json \
    | jq -r 'select(.name=="https").id')
stalwart-cli update NetworkListener $https --field \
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
set provider (stalwart-cli query AcmeProvider --json | jq -r .id)
set domain (stalwart-cli query Domain --json \
    | jq -r 'select(.name=="josefssonit.se").id')
echo "provider=$provider domain=$domain"   # one id each
stalwart-cli update Domain $domain --field \
    'certificateManagement={"@type":"Automatic","acmeProviderId":"'$provider'"}'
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
   set ids (stalwart-cli query NetworkListener --json | jq -rs '[.[]
       | select(.name=="pop3s" or .name=="sieve" or .name=="http").id]
       | join(",")')
   echo $ids   # three ids
   stalwart-cli delete NetworkListener --ids $ids
   ```

3. Run `docker restart stalwart`. From here on the CLI uses
   `STALWART_URL=https://mail.josefssonit.se`, and 8080 answers only in
   recovery mode.
4. Allow the home connection and limit the
   [automatic bans](#automatic-bans).
5. Turn on [MFA](#mfa) for every account.

### 5. Mail records

Take the zone file **after** the last restart (domain menu › View Zone File),
since it follows the settings above. Remove the records below and the four
CNAMEs that exist already, then paste the rest in HostUp under DNS
Management › Import DNS Records › Zone file. Existing records are kept.
Mail starts arriving with the MX record, so create the mailbox first.

Leave out:

- **CAA:** it admits only Stalwart's ACME account, so cert-manager and Caddy
  could no longer get certificates for the domain.
- **TLSA:** each one must be replaced when a certificate's key changes, and
  a stale one makes DANE-aware servers refuse to deliver.

### 6. Check

- `dig +short -x 95.141.241.146` returns `mail.josefssonit.se.`
- Mail to and from Gmail arrives; "Show original" reports SPF, DKIM and DMARC
  as `PASS`. Gmail shows `dkim=neutral (no key)` for the Ed25519 signature;
  the RSA one is what counts.
- Relaying is refused. The name at the end of the URL is the EHLO name, which
  must be a full domain name:

  ```sh
  curl -sv smtp://mail.josefssonit.se/client.example.org \
    --mail-from x@example.org --mail-rcpt someone@example.net \
    -T /dev/null 2>&1 | grep '^<'   # ends with 550 5.7.1 Relay not allowed.
  ```

- `docker logs stalwart` shows real client addresses, over IPv6 too, never
  `10.250.0.x`.
- The blog, the hub and a cluster hostname still answer on :443.

After a few weeks without failures in the TLS reports, set MTA-STS to
`enforce` and update its `_mta-sts` record.

## MFA

Every account has [TOTP](https://stalw.art/docs/auth/authentication/2fa/)
turned on. Stalwart cannot enforce it, so turn it on for each new account, in
the web interface under Account › Credentials › Password.

The code can only be entered in the browser. Everywhere else the account
password is refused, so mail, calendar and contacts clients need OAuth or an
[app password](https://stalw.art/docs/auth/authentication/app-password/),
created under Account › Credentials › App Passwords. Create it before turning
on TOTP, or the client stops working until it has one.

### The CLI

Without a user and password the CLI signs in through the browser, and
remembers it until `stalwart-cli logout`. In fish:

```fish
set -gx STALWART_URL https://mail.josefssonit.se
set -e STALWART_USER STALWART_PASSWORD
stalwart-cli query Account
```

### Lost authenticator

App passwords keep working. The admin turns TOTP off for the account, which
then signs in with the password alone and sets it up again:

```fish
stalwart-cli query Account
stalwart-cli get Account <id>   # which credential is the Password, from 0
stalwart-cli update Account <id> --field credentials/0/otpUrl=null
```

If it is the admin's, do the same in recovery mode, see "Locked out" under
[Operations](#operations). There, `STALWART_URL` is `http://127.0.0.1:8080`,
and `STALWART_USER` and `STALWART_PASSWORD` are those of the recovery admin.

## Sending from an app

Apps in the cluster connect straight to `mail.josefssonit.se:465` (implicit
TLS) and log in as `noreply@josefssonit.se`, each with an
[app password](https://stalw.art/docs/auth/authentication/app-password/) that
can only send. Authentik and Nextcloud do this.

Create the password signed in as `noreply@`, not as the admin: it belongs to
the account that runs the command. The CLI signs in
[through the browser](#the-cli). In fish:

```fish
set -gx STALWART_URL https://mail.josefssonit.se
set -e STALWART_USER STALWART_PASSWORD
stalwart-cli logout   # forget the admin's sign-in
stalwart-cli create AppPassword --field description=<app> --field \
    'permissions={"@type":"Replace","permissions":{"authenticate":true,"emailSend":true}}'
stalwart-cli logout
```

The secret is shown once; put it in the app's `secret.sops.yaml`. The default
limit is 5 app passwords per account. To revoke one, find its id with
`stalwart-cli query AppPassword` and run
`stalwart-cli delete AppPassword --ids <id>`.

The app must send from `noreply@josefssonit.se`. Stalwart
[refuses senders](https://stalw.art/docs/mta/inbound/auth/#sender-verification)
that do not belong to the account.

## Delivery problems

`delivery.*` events in `docker logs stalwart` say what happened to a message;
Management › Emails › Queued shows what is still waiting.

### Outbound port 25

On 2026-12-23 about half of the IPv4 connections to port 25 timed out (Gmail
and Microsoft 5/10, while IPv4 :443 and IPv6 :25 had 10/10), although HostUp
showed the port as open. Stalwart tries IPv4 first, so a message then waits
over two minutes before it goes out over IPv6 or is retried. To test, on the
VPS:

```sh
ip=$(getent ahostsv4 gmail-smtp-in.l.google.com | awk 'NR==1{print $1}')
ok=0; for i in $(seq 20); do
  timeout 3 bash -c "exec 3<>/dev/tcp/$ip/25" 2>/dev/null && ok=$((ok+1))
done; echo "$ok/20"
```

### Microsoft blocks the address

On 2026-12-23 Outlook.com and Hotmail rejected `64.112.124.252` with `550
5.7.1 … (S3140)`: the address or its network is on Microsoft's own list. The
message bounces and is not retried. Unlike `S3150`, `S3140` does not clear by
itself: ask for removal at <https://olcsupport.office.com/> and answer the
first automatic refusal. Microsoft 365 uses a separate list.

This shows whether an address on the VPS is blocked, without sending
anything. `250` means it is not:

```sh
python3 - 95.141.241.146 <<'PY'
import smtplib, sys
s = smtplib.SMTP("eur.olc.protection.outlook.com", 25, timeout=20,
    source_address=(sys.argv[1], 0))
s.ehlo("mail.josefssonit.se"); s.starttls(); s.ehlo("mail.josefssonit.se")
print(s.mail("postmaster@josefssonit.se")); s.quit()
PY
```

### Blocklists do not answer

`X-Spam-Result` in a message's source lists the rules that matched.
`…_BLOCKED` or `…_OPENRESOLVER` there means that a blocklist refused the
query. Test on the VPS; `127.0.0.2` is right, `127.255.255.254` means that the
query went through a public resolver:

```sh
docker exec unbound drill @127.0.0.1 2.0.0.127.zen.spamhaus.org
```

### Changing the IPv4 address

Add the new address next to the old one in HostUp, request port 25 for it and
run the test above before giving up the old one. `hub`, the apex, `www` and
`mail` all point at the address, and it needs its own PTR. The tunnel is down
until `hub` is updated. Moving to another network in HostUp also changes the
IPv6 address.

## Metrics

VMAgent in the cluster scrapes
`https://mail.josefssonit.se/metrics/prometheus` every minute with a password,
and blackbox-exporter opens a TLS connection to 465 and 993. The dashboard is
Mail › Stalwart in Grafana. The alerts are in
`kubernetes/apps/o11y/stalwart/app/prometheusrule.yaml`; Alertmanager has no
receivers yet, so they only show in Grafana.

- **No queue size:** only the Enterprise edition exports it. Many retries in an
  hour raise an alert instead.
- **Port 25 is not watched:** the home connection cannot reach port 25 anywhere.
- **Empty panels are normal:** a counter appears when its event first happens,
  and starts over when Stalwart restarts.

### Setting or changing the password

Never enable the endpoint without a password, since it is public. With the CLI
[signed in](#the-cli) as the admin, in fish:

```fish
set pw (openssl rand -hex 24)
stalwart-cli update Metrics --field \
    'prometheus={"@type":"Enabled","authUsername":"vmagent","authSecret":{"@type":"Value","secret":"'$pw'"}}'
stalwart-cli create Action/ReloadSettings --json '{}'   # or nothing changes

# 401, then 200
curl -so /dev/null -w '%{http_code}\n' \
    https://mail.josefssonit.se/metrics/prometheus
curl -so /dev/null -w '%{http_code}\n' -u vmagent:$pw \
    https://mail.josefssonit.se/metrics/prometheus
echo $pw
```

Put the same password in the cluster with
`sops edit kubernetes/apps/o11y/stalwart/app/secret.sops.yaml`:

```yaml
apiVersion: v1
kind: Secret
metadata:
  name: stalwart-metrics
stringData:
  username: vmagent
  password: <the password>
```

## Logs

The log also goes to VictoriaLogs, see [TOWONEL.md](TOWONEL.md#logs). In
Grafana, this lists the deliveries:

```text
{hostname="jit-vps",attrs.tag="stalwart"} "(delivery."
    | extract "queueId = <queue>," | extract " (<event>) "
```

Failed logins are logged at `debug` and are therefore missing. To
[raise them](https://stalw.art/docs/telemetry/events/) to `info`:

```sh
stalwart-cli create EventTracingLevel --field event=auth.failed \
    --field level=info
stalwart-cli create Action/ReloadSettings --json '{}'
```

## Automatic bans

Stalwart [bans](https://stalw.art/docs/server/auto-ban/) addresses by itself
and closes their connections on every port. CrowdSec does not read its log, and
CrowdSec's allowlist does not apply here.

| Ban | After | For |
| --- | --- | --- |
| Password guessing | 20 failed logins a day | 30 days |
| Unknown recipients, relaying | 35 attempts a day (default) | 30 days |
| SMTP sessions over the time limit | 150 a day (default) | 30 days |
| Scanning | 30 a day, or one request for a path like `/wp-login.php` (default) | 30 days |

- **The home connection must be allowed.** A ban would also stop mail from
  Authentik and Nextcloud, and the metrics.
- **Failed logins also count per account,** from all addresses together. While
  someone guesses an account's password, one mistyped password from an address
  that is not allowed can ban it, for at most a day.
- **IPv6 is banned by /64,** except in that case.

The settings are in Stalwart's database. To set them, with the CLI
[signed in](#the-cli) as the admin, in fish. The home addresses are the same as
on [CrowdSec's allowlist](TOWONEL.md#allowlist), and the times are in
milliseconds:

```fish
for address in <IPv4 address> <IPv6 range>
    stalwart-cli create AllowedIp --field address=$address \
        --field 'reason=home connection'
end
stalwart-cli update Security --json '{
    "authBanRate": {"count": 20, "period": 86400000},
    "authBanPeriod": 2592000000,
    "abuseBanPeriod": 2592000000,
    "loiterBanPeriod": 2592000000,
    "scanBanPeriod": 2592000000
}'
stalwart-cli create Action/ReloadSettings --json '{}'   # or nothing changes
```

To see the bans and lift one:

```fish
stalwart-cli query BlockedIp
stalwart-cli delete BlockedIp --ids <id>
stalwart-cli create Action/ReloadBlockedIps   # or it stays banned
```

## Operations

- **Backups:** none yet. Losing the VPS or `stalwart_data` loses all mail, see
  [#1582](https://github.com/s0undy/home-ops/issues/1582).
- **Updates:** Renovate opens a PR per release; read the release notes. Any
  1.x installs over an older one, but going back is not supported.
- **DKIM:** keys do not rotate with manual DNS.
- **Banned address:** clients see closed connections, see
  [Automatic bans](#automatic-bans).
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
  <https://stalw.art/docs/server/dns/records/>,
  <https://stalw.art/docs/telemetry/metrics/prometheus/>
- HostUp: <https://hostup.se/en/support/open-port-25/>,
  <https://hostup.se/en/support/reverse-dns-ptr/>,
  <https://hostup.se/en/support/change-ip-address/>,
  <https://hostup.se/en/support/vps-ip-addresses/>,
  <https://hostup.se/en/support/vps-firewall/>
- Microsoft's blocklists:
  <https://docs.hetzner.com/robot/dedicated-server/troubleshooting/microsoft-blacklist/>
