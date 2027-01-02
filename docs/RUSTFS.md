# RustFS

[RustFS](https://docs.rustfs.com/en/) is the S3 server on the NAS (horrea). It
runs as a TrueNAS app, not in the cluster, and holds the backups and Forgejo's
packages.

```text
CloudNativePG ─┐
Kopiur ────────┼─HTTPS─▶ horrea-10.josefssonit.se:30292 ──▶ tank/RustFS
Forgejo ───────┘         storage network, 172.16.60.10
```

| Bucket | Used by | Contents |
| --- | --- | --- |
| `cnpg` | CloudNativePG | daily base backups at 02:00 UTC and WAL, kept 30 days |
| `kopiur` | Kopiur | hourly PVC backups of the apps that use `kopiur/backup` |
| `forgejo` | Forgejo | packages and container images |

The only other copy is the weekly one at Hexabyte, see
[OFFSITE.md](OFFSITE.md).

> [!WARNING]
> Never use age-based expiry on these buckets: they hold old objects that are
> still in use.

## Setup

The app is configured by hand in TrueNAS, under Apps › rustfs. Set up and
hardened 2026-12-26, with RustFS 1.1.0 (chart 1.1.49).

| Setting | Value |
| --- | --- |
| API | port 30292 on `172.16.60.10` (`horrea-10`), storage network only |
| Console | port 30293 on `172.16.32.10` (`horrea`) |
| Certificate | `Horrea_Hostup_Prod`, for both names, see [The certificate](#the-certificate) |
| `RUSTFS_CONSOLE_CORS_ALLOWED_ORIGINS` | `https://horrea.josefssonit.se:30293`; the default allows every website |
| `RUSTFS_OBS_METRIC_ENDPOINT` | where it sends its metrics, see [Metrics](#metrics) |
| `RUSTFS_OBS_LOG_STDOUT_ENABLED` | `true`; without it, sending metrics turns off the app's log |
| Data | `/mnt/tank/RustFS`, one disk, not shared over SMB or NFS |
| Snapshots | `tank/RustFS` daily at 00:00, kept 14 days |

- The console is at <https://horrea.josefssonit.se:30293/rustfs/console/>.
  Without the path it answers 403.
- The API cannot be reached from the LAN, so test it from a pod.
- Containers on the VPS reach the API through the tunnel, see
  [TOWONEL.md](TOWONEL.md#rustfs).
- Nothing done through S3 can delete the ZFS snapshots.
- The TrueNAS S3 service is a different server and stays off.

## Users and policies

Each app has its own user, limited to its own bucket. The user name is the
access key and the user's password is the secret key; there are no separate
access keys.

| User | Policy | Secret | Fields |
| --- | --- | --- | --- |
| `cnpg` | `cnpg-rw` | `kubernetes/apps/databases/cloudnative-pg/operator/secret.sops.yaml` | `S3_ACCESS_KEY`, `S3_SECRET_KEY` |
| `kopiur` | `kopiur-rw` | `kubernetes/components/kopiur/secret/secret.sops.yaml` | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` |
| `forgejo` | `forgejo-rw` | `kubernetes/apps/dev/forgejo/app/secret.sops.yaml` | `S3_ACCESS_KEY`, `S3_SECRET_KEY` |
| `offsite` | `offsite-ro` | `kubernetes/apps/kopiur-system/offsite-backup/app/secret.sops.yaml` | `RCLONE_CONFIG_RUSTFS_ACCESS_KEY_ID`, `RCLONE_CONFIG_RUSTFS_SECRET_ACCESS_KEY` |

> [!WARNING]
> Never create an access key under the admin account. Without a policy of its
> own it has full admin rights, and the console shows that only as an empty
> `Statement`. Changing the admin secret does not disable such a key.

The `-rw` policies only differ in the bucket name, which is in both `Resource`
lines:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": [
        "s3:ListBucket",
        "s3:ListBucketMultipartUploads",
        "s3:GetBucketLocation",
        "s3:GetBucketVersioning"
      ],
      "Resource": ["arn:aws:s3:::cnpg"]
    },
    {
      "Effect": "Allow",
      "Action": [
        "s3:GetObject",
        "s3:PutObject",
        "s3:DeleteObject",
        "s3:AbortMultipartUpload",
        "s3:ListMultipartUploadParts"
      ],
      "Resource": ["arn:aws:s3:::cnpg/*"]
    }
  ]
}
```

`offsite-ro` covers all three buckets, and can only read:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["s3:ListBucket", "s3:GetBucketLocation"],
      "Resource": [
        "arn:aws:s3:::cnpg",
        "arn:aws:s3:::forgejo",
        "arn:aws:s3:::kopiur"
      ]
    },
    {
      "Effect": "Allow",
      "Action": ["s3:GetObject"],
      "Resource": [
        "arn:aws:s3:::cnpg/*",
        "arn:aws:s3:::forgejo/*",
        "arn:aws:s3:::kopiur/*"
      ]
    }
  ]
}
```

### Changing a password

1. Generate one with `openssl rand -hex 32` and set it on the user in the
   console. The app cannot reach its bucket until step 2 is deployed.
2. Change it in the secret with `sops edit`, commit and push. Touch only the
   fields in the table: `KOPIA_PASSWORD` in the Kopiur secret decrypts every
   Kopiur backup, and `password` in the Postgres secret is the superuser's.
3. Check the app:
   - **Postgres:** force a WAL upload, and see that `last_archived_wal` moves:

     ```sh
     kubectl -n databases exec postgres-1 -c postgres -- \
       psql -c 'select pg_switch_wal()'
     kubectl -n databases exec postgres-1 -c postgres -- \
       psql -c 'select * from pg_stat_archiver'
     ```

     Run it on the primary, which `kubectl -n databases get cluster` shows.
   - **Kopiur:** `just kopiur snapshot prowlarr`
   - **Forgejo:** pull a package. It restarts by itself when the secret changes.

The admin secret is changed in the TrueNAS app settings, which restarts RustFS.
Keep the account name. The users and their policies are not affected. It is
stored only in the password manager.

## Kopiur's index files

Kopia writes about 900 small index files a day and only merges them once their
epoch has closed, which it checks when maintenance runs. The default minimum of
24 hours kept well over 1000 of them around, which raised `TooManyIndexBlobs`.

`minDuration` in
`kubernetes/apps/kopiur-system/kopiur/repository/clusterrepository.yaml` is
therefore 5 hours. Kopiur's docs suggest 6, but maintenance runs every 6 hours
with up to 30 minutes of jitter, so that would often just miss. Removing the
setting does not restore the default.

`kubectl get clusterrepository horrea -o wide` shows the number of files.

## Metrics

RustFS has no endpoint to scrape. It pushes its metrics to VictoriaMetrics over
OTLP every 30 seconds, with `RUSTFS_OBS_METRIC_ENDPOINT` set to:

```text
https://vmetrics.josefssonit.se/opentelemetry/v1/metrics?extra_label=job=rustfs&extra_label=instance=horrea
```

The dashboard is TrueNAS › RustFS in Grafana.

- **Do not use `RUSTFS_OBS_ENDPOINT`:** it also sends logs and traces, which
  VictoriaMetrics does not accept.
- **The alerts and the dashboard match on `job="rustfs"`,** which only exists
  because of the `extra_label` in the URL.
- **If `vmetrics` gets a login,** RustFS needs it too. It can send a header with
  `RUSTFS_OBS_ENDPOINT_METRICS_HEADERS`, as `Authorization=Bearer%20<token>`.
- **Bucket sizes can be old or missing:** they need a complete scan, and the
  scanner can fail on `kopiur`, which changes all the time. The dashboard shows
  their age, and the total size on disk, which does not depend on the scanner.
- **Empty panels are normal:** a counter appears when its event first happens,
  and starts over when RustFS restarts.

If metrics are missing, look for `OTLP export` in the app's log in TrueNAS, and
run this in its shell, which should print `OK`:

```sh
curl https://vmetrics.josefssonit.se/health
```

## Alerts

| Alert | Fires when |
| --- | --- |
| `RustfsDown` | the API has not accepted TLS connections for 10 minutes |
| `RustfsCertificateExpiring` | the certificate it serves has less than 14 days left |
| `RustfsNotReady` | RustFS runs but has reported for 10 minutes that it cannot serve requests |
| `RustfsMetricsMissing` | the API answers but no metrics have arrived for 15 minutes |
| `RustfsDriveOffline` | RustFS has not been able to use its data directory for 5 minutes |
| `RustfsDriveErrors` | the data directory gave I/O errors or timeouts in the last 15 minutes |
| `PostgresWalArchivingFailing` | more than 2 WAL files have waited for 15 minutes |
| `PostgresBackupStale` | the last base backup is older than 26 hours |

They are in `kubernetes/apps/o11y/rustfs/` and
`kubernetes/apps/databases/cloudnative-pg/cluster/prometheusrule.yaml`. Kopiur's
chart has its own. Alertmanager has no receivers yet, so they only show in
Grafana.

### The certificate

`Horrea_Hostup_Prod` is a Let's Encrypt certificate that TrueNAS renews by
itself. The TrueNAS web UI uses it too.

TrueNAS has no built-in support for Hostup, so the ACME DNS-Authenticator
`Hostup` is of the type shell. It runs a script that creates and removes the
challenge records:

| Setting | Value |
| --- | --- |
| Script | `/mnt/tank/scripts/hostup-dns.py`, a copy of `scripts/truenas-acme/hostup-dns.py` |
| User | `acme-dns`, used for nothing else |
| API key | `/mnt/tank/scripts/hostup-api-key`, readable only by `acme-dns`, see [HOSTUP.md](HOSTUP.md#the-api-keys) |
| Timeout and delay | 60 seconds each |
| Renewal | 30 days before expiry, tried once a day |

- **A renewal restarts RustFS:** TrueNAS redeploys the app with the new
  certificate, so S3 is gone for a few seconds.
- **TrueNAS does not notice when the script fails.** Let's Encrypt then reports
  a missing TXT record. The reason is in the log, in a root shell on the NAS:

  ```sh
  journalctl -t hostup-dns
  ```

- **Keep no ACME certificates that cannot renew,** such as old or staging ones.
  The first renewal that fails stops the run, and the certificates after it are
  not renewed.
- **The authenticator of a certificate cannot be changed.** Create a new
  certificate from the CSR `Horrea_CSR` instead, and select it in
  the app and under System › General Settings.
- **Changes to the script** must be copied to the NAS by hand.

To test the script, run this in a root shell on the NAS, look for the record
with `dig`, and run it again with `unset`:

```sh
sudo -u acme-dns /mnt/tank/scripts/hostup-dns.py set josefssonit.se \
  _acme-challenge.horrea.josefssonit.se test
```

## Updating

1. Read the [release notes](https://github.com/rustfs/rustfs/releases) and the
   [advisories](https://github.com/rustfs/rustfs/security/advisories). Install
   security fixes within a few days.
2. Take a manual snapshot of `tank/RustFS`.
3. Update the app in TrueNAS.
4. Check all three apps as in [Changing a password](#changing-a-password).

Rolling back `tank/RustFS` to a snapshot drops every backup, package and user
change made since. Do it only if the data is damaged.

## Restoring

Both tests below were run on 2026-12-26 and took under two minutes each. Every
database came back with the same tables and row counts, and Prowlarr's files
were identical except for its active log.

All of it needs `age.key`, which decrypts the secrets in this repo. Keep a copy
outside the cluster and the NAS.

If the NAS is gone, restore from Hexabyte, see
[OFFSITE.md](OFFSITE.md#restoring).

### Testing Postgres

This cluster only reads from the bucket. It has no `spec.plugins`, so it
archives nothing.

```yaml
apiVersion: postgresql.cnpg.io/v1
kind: Cluster
metadata:
  name: postgres-restore-test
  namespace: databases
spec:
  instances: 1
  imageName: <the one in cluster.yaml>
  storage:
    size: 20Gi
    storageClass: ceph-rbd
  postgresql:
    parameters:
      max_connections: "300" # recovery fails if lower than in cluster.yaml
      shared_buffers: 512MB
  bootstrap:
    recovery:
      source: origin
  externalClusters:
    - name: origin
      plugin:
        name: barman-cloud.cloudnative-pg.io
        parameters:
          barmanObjectName: postgres
          serverName: postgres
```

Compare some row counts with the live cluster, then delete it:

```sh
kubectl -n databases delete cluster postgres-restore-test
```

### Restoring Postgres for real

Not tested. `cluster.yaml` ends with a commented-out `bootstrap.recovery` block
for this. `externalClusters` must read from the old `serverName` (`postgres`),
and the archiver under `spec.plugins` must write to a **new** one. Otherwise the
new cluster writes into the backup it was restored from. CloudNativePG normally
refuses that, but `skipEmptyWalArchiveCheck` in `cluster.yaml` turns the check
off.

### Testing a Kopiur backup

Pick a snapshot with `just kopiur snapshots prowlarr`, then restore it into a
new volume:

```yaml
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: prowlarr-restore-test
  namespace: media
spec:
  accessModes: [ReadWriteOnce]
  storageClassName: ceph-rbd
  resources:
    requests:
      storage: 5Gi
---
apiVersion: kopiur.home-operations.com/v1alpha1
kind: Restore
metadata:
  name: prowlarr-restore-test
  namespace: media
spec:
  mover:
    securityContext:
      runAsUser: 568
      runAsGroup: 568
  policy:
    onMissingSnapshot: Fail
  source:
    snapshotRef:
      name: <snapshot>
  target:
    pvcRef:
      name: prowlarr-restore-test
```

When its phase is `Completed`, mount the volume in a pod to look at the files.
Delete the pod, the `Restore` and the PVC afterwards.

### Restoring an app for real

`just kopiur restore <app> <snapshot>` stops the app, **overwrites its volume**
and starts it again. A new PVC, as in a rebuilt cluster, is filled from the
latest snapshot by itself. Neither was part of the test.

## Sources

- RustFS:
  <https://docs.rustfs.com/en/installation/requirement/checklists/security-checklists>,
  <https://docs.rustfs.com/en/operations/credentials>,
  <https://docs.rustfs.com/en/reference/environment-variables>,
  <https://docs.rustfs.com/en/administration/data/lifecycle-management>,
  <https://docs.rustfs.com/en/operations/observability>, and the 1.1.0 source:
  `crates/iam/src/sys.rs`, `rustfs/src/admin/access_key_identity.rs`,
  `crates/obs/src/telemetry/otel.rs`
- TrueNAS, the 27.0.1 middleware source: `plugins/acme_protocol_/`,
  `plugins/crypto_/renew_certs.py` and `plugins/apps/cert_attachments.py`
- VictoriaMetrics:
  <https://docs.victoriametrics.com/victoriametrics/integrations/opentelemetry/>
- Kopiur: <https://kopiur.home-operations.com/maintenance/>
- Kopia, the v0.23.1 source: `internal/epoch/`
- CloudNativePG: `docs/src/recovery.md` in v1.31.0, and `usage.md` of
  plugin-barman-cloud v0.16.0
