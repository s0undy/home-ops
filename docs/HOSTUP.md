# Moving DNS from Cloudflare to Hostup

The zone `josefssonit.se` moves from Cloudflare to Hostup DNS. Public
traffic already goes through towonel (see [TOWONEL.md](TOWONEL.md)), so
Cloudflare only hosts the zone and solves cert-manager's DNS01 challenges.
Two in-house webhooks replace it:

- [external-dns-hostup-webhook](https://git.josefssonit.se/s0undy/external-dns-hostup-webhook)
  as the provider of `hostup-dns`, which replaces `cloudflare-dns`.
- [cert-manager-hostup-webhook](https://git.josefssonit.se/s0undy/cert-manager-hostup-webhook)
  as the DNS01 solver of `letsencrypt-production`.

Versions: external-dns webhook v0.3.0, cert-manager webhook v0.2.1 (chart
`oci://git.josefssonit.se/s0undy/charts/cert-manager-hostup-webhook`).

## Status (2026-12-09, 20:50 UTC)

| Stage | State |
| --- | --- |
| 0. Preparation | Done. Only `hub` A and AAAA were hand-made; one API key |
| 1. cert-manager webhook | Done (`5fe3abd8`) |
| 2. Fill the Hostup zone | Done (`3383f40b`): 11 CNAMEs and their TXT records |
| 3. Switch the nameservers | Done; caches have expired |
| 4. cert-manager to Hostup | Committed; renewal still to be verified |
| 5. Remove cloudflare-dns | Not started |
| 6. Documentation and cleanup | Not started |

- The wildcard was renewed through Cloudflare at 19:07 UTC, before the
  switch: valid until **2026-12-15 11:07 UTC**, cert-manager renews it
  by itself at 2026-12-13 05:47 UTC.
- The `.se` servers delegate to Hostup since 2026-12-08 20:40 UTC. The old
  24-hour NS TTL has passed, and 1.1.1.1 returns Hostup's nameservers, so
  Stage 4 (the ClusterIssuer and the renamed `hostup-api-key` Secret) can
  be committed.

## Decisions

- The domain is registered at Hostup. Hostup signs the zone (it runs on
  Cloudflare's DNS) and `.se` publishes the matching DS record, so DNSSEC
  is active: remove the DS before moving the zone anywhere unsigned.
- The Hostup zone starts empty: nothing is imported. external-dns fills in
  its records, hand-made records are recreated by hand.
- external-dns and cert-manager share one Hostup API key (`write:dns`,
  limited to the zone). Hostup counts 300 requests per 5 minutes per key,
  so the external-dns webhook is capped at 250 (`REQUEST_BUDGET`) to leave
  room for DNS01 challenges.
- The apex and `www` are proxied Cloudflare records for another VPS. They
  are not moved: they stop resolving at the nameserver switch until they
  are set up on the towonel VPS, which is a separate change.
- Images and the chart come from Forgejo for now; they move to a GitHub
  mirror later. Until then a cluster rebuilt from scratch cannot pull the
  webhooks before Forgejo is up.
- The wildcard certificate keeps the `shortlived` profile, and the switch
  goes straight to Let's Encrypt production, without a staging issuer.
- cert-manager keeps 1.1.1.1 over DoH as its recursive resolver for the
  propagation check; that is not tied to where the zone is hosted.
- Each stage is committed straight to `main`.

## The certificate window

The wildcard `josefssonit-se-production` lives about 6 days. The Cloudflare
solver stops working once the nameservers move, and the Hostup solver only
works after that. Stage 3 renews the certificate just before the switch,
so stages 3 and 4 must finish within its lifetime.

## Stages

### Stage 0: Preparation (by hand)

1. Export the Cloudflare zone. Records external-dns does not manage must be
   recreated in Hostup by hand: at least `hub` A and AAAA, and anything for
   mail, verification or the apex. external-dns manages `external` (CNAME
   to `hub`), the hostnames of the HTTPRoutes on `envoy-external` and their
   `k8s.*` TXT ownership records.
2. Create the Hostup API key (in `hostup-dns-secret`). Note its expiry:
   at most one year.
3. Lower the TTLs of the hand-made records in Cloudflare a day ahead.

### Stage 1: Deploy the cert-manager webhook

- A second OCIRepository and HelmRelease, `cert-manager-hostup-webhook`, in
  `kubernetes/apps/cert-manager/cert-manager/app/`. It `dependsOn` the
  `cert-manager` HelmRelease because its chart creates cert-manager Issuers
  and Certificates for its own TLS, and is health-checked by the
  `cert-manager` Kustomization.
- `letsencrypt-production` stays on the Cloudflare solver. The webhook
  reads its API key only when solving, so the Secret comes in Stage 4.

Check: the HelmRelease is Ready and
`kubectl get apiservice | rg acme.josefssonit.eu` shows it Available.

### Stage 2: Fill the Hostup zone

1. By hand: create the hand-made records from Stage 0 in Hostup.
2. In `kubernetes/apps/network/hostup-dns/`: bump the webhook to v0.3.0,
   set `REQUEST_BUDGET`, drop `--default-targets` and
   `--force-default-targets`, and add
   `./hostup-dns/ks.yaml` back to `network/kustomization.yaml`.
   cloudflare-dns keeps running: the two write to different providers.

Check: `dig @primary.ns.hostup.se <name>` answers like Cloudflare for every
record, the hostup-dns logs are clean and the `zone_records` metric is well
under 200.

Rollback: remove `hostup-dns` from the kustomization again.

### Stage 3: Switch the nameservers (by hand)

1. Renew the wildcard while Cloudflare still answers:
   `mise exec aqua:cert-manager/cmctl -- cmctl renew -n network
   josefssonit-se-production`.
2. In Hostup, set the domain's nameservers to `primary.ns.hostup.se` and
   `secondary.ns.hostup.se`.

Check: `dig +trace NS josefssonit.se` shows Hostup from the `.se` servers;
wait out the old NS TTL; public names still work through towonel.

Rollback: turn off DNSSEC in Hostup and wait until the DS is gone from
`.se`, then set Cloudflare's nameservers again; its records are unchanged.

### Stage 4: Switch cert-manager to Hostup

1. `sops edit kubernetes/apps/cert-manager/cert-manager/app/secret.sops.yaml`:
   rename the Secret from `cert-manager-secret` to `hostup-api-key` and
   replace the Cloudflare token with the same Hostup key as in
   `hostup-dns-secret`, under the key `api-key`. This also removes the
   Cloudflare token from the repository.
2. Replace the `cloudflare` solver of `letsencrypt-production` with:

   ```yaml
   webhook:
     groupName: acme.josefssonit.eu
     solverName: hostup
     config:
       apiKeySecretRef:
         name: hostup-api-key
         key: api-key
   ```

3. Commit only once public resolvers (1.1.1.1) return Hostup's
   nameservers. After Flux applies it, renew the wildcard again and watch
   `kubectl get challenges -A`.

Check: the certificate is Ready with a new `notAfter`.

### Stage 5: Remove cloudflare-dns

- Delete `kubernetes/apps/network/cloudflare-dns/` and its entry in
  `network/kustomization.yaml`.
- Rename the `cloudflare-dns` release in
  `bootstrap/helmfile.d/00-crds.yaml` to `hostup-dns`.

Check: `flux get ks -A` and `flux get hr -A` are all Ready.

### Stage 6: Documentation and cleanup

- Replace the Cloudflare references in `README.md`, `AGENTS.md`,
  `docs/BOOTSTRAP.md` (the Cloudflare section becomes the Hostup API keys,
  plus the Forgejo bootstrap gap) and `docs/TOWONEL.md`, and the stale
  comments in `forgejo/app/helmrelease.yaml` and
  `coredns/app/configmap.yaml`.
- Replace this plan with an operations doc.
- By hand: revoke the Cloudflare API token and, a few days later, delete
  the Cloudflare zone.
