# Hostup DNS

The public zone `josefssonit.se` is hosted by [Hostup](https://hostup.se),
which is also the domain's registrar. It replaced Cloudflare on 2026-12-08.
Two in-house webhooks manage it:

- [external-dns-hostup-webhook](https://github.com/s0undy/external-dns-hostup-webhook)
  is the provider of external-dns (`hostup-dns`), which writes the public
  records.
- [cert-manager-hostup-webhook](https://github.com/s0undy/cert-manager-hostup-webhook)
  solves the DNS01 challenges of `letsencrypt-production`.

Both are developed and built on Forgejo, but the cluster pulls their images
and chart from `ghcr.io`. Keep it that way: Forgejo runs in this cluster
behind the certificate the webhook obtains, so a rebuilt cluster could not
pull from it. The chart's own image default is Forgejo, so its HelmRelease
must keep setting `image.repository`.

## Files

| Path | Purpose |
| --- | --- |
| `kubernetes/apps/network/hostup-dns/` | external-dns with the webhook as a sidecar |
| `…/hostup-dns/app/secret.sops.yaml` | `hostup-dns-secret`: the API key |
| `kubernetes/apps/cert-manager/cert-manager/app/` | cert-manager, its webhook and the ClusterIssuer |
| `…/cert-manager/app/secret.sops.yaml` | `hostup-api-key`: the same API key |
| `kubernetes/apps/network/envoy-gateway/app/certificate.yaml` | the wildcard certificate |
| `scripts/truenas-acme/hostup-dns.py` | solves the DNS01 challenges of the NAS, see [RUSTFS.md](RUSTFS.md#the-certificate) |

## Records

| Record | Managed by |
| --- | --- |
| `hub`, apex and `www` A and AAAA | hand, in Hostup |
| `mail` A and AAAA, and the mail records (see [MAIL.md](MAIL.md)) | hand, in Hostup |
| `external` CNAME to `hub` | external-dns, from towonel-agent's DNSEndpoint |
| a CNAME to `external` per HTTPRoute on `envoy-external` | external-dns |
| `reg-cname.*` TXT | external-dns, its ownership records |
| `_acme-challenge` TXT | cert-manager, only during a challenge |
| `_acme-challenge.horrea` and `_acme-challenge.horrea-10` TXT | TrueNAS, only during a challenge |

- external-dns runs with `policy: sync`: removing an HTTPRoute removes its
  record. It leaves records without its ownership TXT alone.
- Keep every record DNS only, never proxied; see
  [TOWONEL.md](TOWONEL.md#dns).
- The apex and `www` point at the towonel VPS, which serves the blog; see
  [TOWONEL.md](TOWONEL.md#blog).
- Hostup publishes at most 200 records per zone. The webhook exports
  `zone_records` (24 on 2026-12-09).

## DNSSEC

Hostup signs the zone and `.se` publishes the matching DS record. Before
moving the zone to other nameservers, turn off DNSSEC in Hostup and wait
until the DS is gone from `.se`, or validating resolvers will refuse every
name.

## The API keys

There are two keys from Hostup's
[API Management](https://cloud.hostup.se/api-management), both with the
`write:dns` scope and limited to the zone. Both webhooks share one, and the NAS
has its own.

Hostup allows 300 requests per 5 minutes per key and blocks the key above
that. external-dns is capped at 250 (`REQUEST_BUDGET`), which leaves the
rest to DNS01 challenges.

A key lives at most one year and its expiry cannot be changed, so replace it
before then:

1. Create the new key in Hostup.
2. Put it under `api-key` in both Secrets:

   ```sh
   sops edit kubernetes/apps/network/hostup-dns/app/secret.sops.yaml
   sops edit kubernetes/apps/cert-manager/cert-manager/app/secret.sops.yaml
   ```

3. Commit, push and `just kube reconcile`. Reloader restarts `hostup-dns`;
   cert-manager's webhook reads the key at every challenge.
4. Check external-dns and renew the certificate (below), then delete the
   old key.

The key of the NAS was made on 2026-12-26. To replace it, run this in a root
shell on the NAS and paste the new key, then test it as in
[RUSTFS.md](RUSTFS.md#the-certificate):

```sh
read -rs k; print -r -- "$k" > /mnt/tank/scripts/hostup-api-key
```

## Operations

- **Check external-dns:** the log should say `All records are already up to
  date`.

  ```sh
  kubectl -n network logs deploy/hostup-dns --all-containers --since=10m
  ```

- **Renew the certificate:** `josefssonit-se-production` lives about 6 days
  (the `shortlived` profile) and cert-manager renews it by itself. To renew
  it now:

  ```sh
  mise exec aqua:cert-manager/cmctl -- cmctl renew -n network \
    josefssonit-se-production
  kubectl -n network get challenges --watch
  ```

  It takes about three minutes: the apex and the wildcard are validated one
  after the other. cert-manager checks propagation through 1.1.1.1 over
  DoH.
- **A challenge is stuck:** `kubectl -n network describe challenges` and

  ```sh
  kubectl -n cert-manager logs deploy/cert-manager-hostup-webhook
  ```

  Hostup answers `500` to a key that is over its request limit; wait 5
  minutes.
- **SERVFAIL from a resolver:** 1.1.1.1 failed some lookups on 2026-12-09,
  the day after the switch, with `RRSIGs Missing` while Hostup's servers
  answered correctly. It cleared by itself.
