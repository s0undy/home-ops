# Mail backup plan

Plan for the backup item in [MAIL.md](MAIL.md#to-do), researched 2026-12-26.
**Nothing here is set up yet.** When it is, move what still matters to MAIL.md
and delete this file.

Stalwart backs itself up to S3 on TrueNAS through the towonel tunnel. Later the
backups are also copied to an external provider.

```text
stalwart ──TLS──▶ towonel:30292 ══iroh══▶ towonel-agent ──▶ horrea-10:30292
                  (edge network only)                      RustFS, own bucket
```

## Status

Decided 2026-12-26:

- The RustFS instance that already runs, 1.1.0, see [RUSTFS.md](RUSTFS.md). It
  also holds the Postgres, Kopiur and Forgejo data, which is an accepted risk,
  see [Why](#why).
- A user that can only upload, to a bucket with Object Lock for 14 days and a
  quota.

Proposed, not yet confirmed: expiry after 30 days.

Needed before starting:

- [ ] Size of `stalwart_data`, which decides the retention and the quota.
- [ ] The expiry test under [Tests](#4-tests). It decides whether RustFS can
  delete old backups by itself.

## Steps

### 1. RustFS

1. Take a manual snapshot of `tank/RustFS`. The daily ones already cover the new
   bucket, and nothing done through S3 can delete them.
2. Create the bucket `stalwart` **with Object Lock switched on**, which also
   turns on versioning.

   | Setting | Value |
   | --- | --- |
   | Default retention | 14 days, governance mode |
   | Lifecycle | expire after 30 days, noncurrent versions 3 days later |
   | Quota | about 40 times the size of one backup |

   Governance mode still lets the admin account clean up, for example when a
   hacked VPS has filled the quota. The VPS user cannot bypass it.
3. Create the policy `stalwart-put`. It has no list, read or delete, unlike the
   ones in RUSTFS.md:

   ```json
   {
     "Version": "2012-10-17",
     "Statement": [
       {
         "Effect": "Allow",
         "Action": ["s3:PutObject"],
         "Resource": ["arn:aws:s3:::stalwart/*"]
       }
     ]
   }
   ```

4. Create the user `stalwart` with only that policy and a password from
   `openssl rand -hex 32`. The user name is the access key and the password is
   the secret key.

### 2. Tunnel

1. In `kubernetes/apps/network/towonel-agent/app/helmrelease.yaml`, add to
   `tcpServices`:

   ```yaml
   - name: vps-backup
     origin: horrea-10.${SECRET_DOMAIN}:30292
     listen_port: 30292
   ```

2. In `vps/towonel/compose.yaml`, give the towonel service the name of the
   certificate. Do **not** publish the port.

   ```yaml
   networks:
     default:
       aliases: [horrea-10.josefssonit.se]
   ```

3. Check from a container on the `edge` network that the name resolves to
   towonel and that the certificate is valid.
4. Check from outside that port 30292 on the VPS is closed. The tunnel reaches
   the whole S3 API, including the admin functions, from every container on the
   `edge` network. The console on 30293 stays out of it.

### 3. Stalwart

1. Create a key with `openssl rand -base64 32`, store it in the password
   manager, and add it as a `SymmetricKey`. A copy also sits inside the backup,
   where it is of no use for a restore.
2. Under Settings › Storage › Data Retention › Backup, set:

   | Field | Value |
   | --- | --- |
   | Target | S3, custom region, `https://horrea-10.josefssonit.se:30292` |
   | Bucket | `stalwart` |
   | Allow invalid certificates | off |
   | Encryption key | the key above |
   | Verify | `full` |
   | Schedule | daily at 03:00, the default |

3. Reload the settings and start a backup by hand. The log should show
   `store.data-store-backed-up`:

   ```sh
   stalwart-cli create Action/ReloadSettings --json '{}'
   stalwart-cli create Task/StoreMaintenance \
     --field maintenanceType=backup \
     --field 'status={"@type":"Pending","due":"<now, in UTC>"}'
   ```

### 4. Tests

Done on a throwaway RustFS 1.1.0 with a single disk, 2026-12-26:

- [x] The user can upload, also in parts, but not list, read or delete.
- [x] It cannot read, write or copy from another bucket.
- [x] Uploading over an existing backup keeps the original version, and the user
  cannot shorten its retention or change the lock or lifecycle settings.
- [x] The quota refuses uploads once the bucket is full.

To do on the real instance:

- [ ] A one-day expiry rule deletes objects from a scratch bucket. **Do this
  first.** The scanner that runs these rules kept failing on `kopiur` on
  2026-12-26, and this bucket shares it.
- [ ] Expired backups free up space, also in a bucket with Object Lock. The docs
  do not mention how expired delete markers are removed.
- [ ] The quota also works here, since it may depend on the same scanner.
- [ ] The first three checks above, with the real user, from the VPS.
- [ ] A backup restores into a throwaway container, see [Restoring](#restoring).

### 5. Alerts

- **No backup for 26 hours.** Use the log line, not the metric: the counter
  starts over when Stalwart restarts, so a new backup can go unseen. VMAlert
  only queries metrics today, so this needs a second VMAlert that points at
  VictoriaLogs.
- **S3 errors.** Add `s3_error` to the pattern in `StalwartStoreErrors`, which
  does not match it. Failed uploads are retried after 1 minute, then at growing
  intervals up to 6 hours.

### 6. Documentation

Update MAIL.md, TOWONEL.md and RUSTFS.md. The to-do in MAIL.md says that
`s3:PutObject` alone is enough, which is wrong: it also allows overwriting, so
the bucket needs Object Lock.

### 7. External copy, later

An `rclone` CronJob in the cluster that copies from S3 to S3 with a read-only
key, and separate credentials and retention at the provider. Not TrueNAS Cloud
Sync: it copies datasets, and RustFS stores objects in its own format. The
backups are already encrypted, so no `crypt` remote is needed.

## Restoring

Not tested. The tunnel ends on the VPS, so losing the VPS also loses the way
through it. Download the backup on the LAN and copy it to the new VPS.

- Stalwart never reads from S3: it restores from a local directory.
- It needs the key, and `config.json` from `stalwart_etc`, which only points at
  the database. Note its contents in MAIL.md instead of backing it up.
- Use the same Stalwart version. Restoring to another one is not documented.
- The container runs as uid 2000, which must be able to read the backup and the
  key.

```sh
docker stop stalwart
docker run --rm \
  -v stalwart_etc:/etc/stalwart -v stalwart_data:/var/lib/stalwart \
  -v /root/restore:/restore:ro \
  <image from compose.yaml> --config /etc/stalwart/config.json \
  --restore-backup /restore --backup-key-file /restore/backup.key
docker start stalwart
```

`--force` replaces an existing database and everything written since the backup.

`towonel_data` has no automatic backup either, see
[TOWONEL.md](TOWONEL.md#operations).

## Why

- **Stalwart's own backup.** It runs while the server is up, and has been
  there since 1.2.2. We run 1.3.2, where it also works with the database in a
  volume. Each backup is a full copy, so 30 of them take 30 times the
  compressed size. Stalwart never deletes any. `full` needs room on the VPS for
  one compressed copy.
- **End-to-end TLS.** towonel sends no PROXY header to raw TCP services unless
  told to, so the bytes arrive unchanged. All four nodes have an address on the
  storage network, so the agent may run on any of them.
- **The shared RustFS instance.** A second one would be safer, but is one more
  app to run. RustFS has had many access-control advisories, some of which let a
  user reach other buckets. With a shared instance, such a bug would expose the
  Postgres backups, which are not encrypted, to a hacked VPS. The upload-only
  user, Object Lock, the quota and the ZFS snapshots limit the damage. In
  return, security fixes for RustFS must be installed within a few days.
- **Object Lock, not only versioning.** Before 1.0.2, `s3:PutObject` was enough
  to rewrite an existing version, except a locked one.
- **ZFS snapshots.** RustFS 1.0.0 came out on 2026-09-16 and is still young.

## Sources

- Stalwart: <https://stalw.art/docs/management/backup/>,
  <https://stalw.art/docs/ref/object/data-retention/>,
  <https://stalw.art/docs/ref/object/symmetric-key/>,
  <https://stalw.art/docs/storage/backends/s3/>, and the v1.3.2 source:
  `crates/store/src/backup/`, `crates/store/src/backend/rocksdb/backup.rs`,
  `crates/services/src/task_manager/`
- towonel: <https://towonel.dev/docs/agent/tcp-udp/>, and the v1.16.0 source:
  `crates/towonel-agent/src/config.rs`
- RustFS:
  <https://docs.rustfs.com/administration/data/object/object-lock>,
  <https://docs.rustfs.com/administration/data/object/versioning>,
  <https://docs.rustfs.com/en/administration/data/lifecycle-management>,
  <https://github.com/rustfs/rustfs/security/advisories>,
  <https://github.com/rustfs/rustfs/issues/10820>
- TrueNAS:
  <https://www.truenas.com/docs/scale/25.10/scaletutorials/dataprotection/cloudsynctasks/>
