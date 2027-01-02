# Off-site backup

Two nightly CronJobs copy the data on the NAS to
[Hexabyte](https://hexabyte.se/en/docs/products/object-storage/) in Umeå, with
rclone. They are in `kubernetes/apps/kopiur-system/offsite-backup/`.

| CronJob | Time | From | To, in the bucket `s0undy-home-ops` |
| --- | --- | --- | --- |
| `offsite-backup-rustfs` | 05:00 | RustFS: `cnpg`, `forgejo` | `crypt/`, encrypted by rclone |
| | | RustFS: `kopiur` | `kopiur/`, as it is, Kopia has encrypted it |
| `offsite-backup-nextcloud` | 05:30 | `tank/Nextcloud`, without the logs | `crypt/`, encrypted by rclone |

- **Not included:** the datasets Media, PVE and Windows, and the mail on the
  VPS, see [MAIL.md](MAIL.md).
- **The key in the cluster cannot delete anything,** so a leaked key cannot
  destroy the backup. Files deleted at home therefore stay until a
  [clean-up](#clean-up).
- **Overwritten and deleted versions** are removed after 30 days.
- **Price:** SEK 6.60 a month excluding VAT for up to 100 GB, then SEK 66 per
  TB. It started at about 20 GB and grows by 6-8 GB a month.

> [!WARNING]
> A restore needs `age.key` and `CRYPT_PASSWORD`. Keep both in the password
> manager. Without them the backup is useless.

## Setup

### 1. The bucket

Needs a Hexabyte key with access to **all buckets**. In fish:

```fish
read -gxs -P 'Access key: ' AWS_ACCESS_KEY_ID
read -gxs -P 'Secret key: ' AWS_SECRET_ACCESS_KEY
set -gx AWS_ENDPOINT_URL https://s3.hexabyte.se
set -gx AWS_REGION ume1

mise x awscli@2 -- aws s3api create-bucket --bucket s0undy-home-ops \
    --object-lock-enabled-for-bucket
mise x awscli@2 -- aws s3api put-object-lock-configuration \
    --bucket s0undy-home-ops --object-lock-configuration \
    'ObjectLockEnabled=Enabled,Rule={DefaultRetention={Mode=GOVERNANCE,Days=30}}'
mise x awscli@2 -- aws s3api put-bucket-lifecycle-configuration \
    --bucket s0undy-home-ops --lifecycle-configuration '{"Rules":[{
      "ID":"cleanup","Status":"Enabled","Filter":{"Prefix":""},
      "Expiration":{"ExpiredObjectDeleteMarker":true},
      "NoncurrentVersionExpiration":{"NoncurrentDays":30},
      "AbortIncompleteMultipartUpload":{"DaysAfterInitiation":7}}]}'
```

The lifecycle rule only removes old versions. Never add one that expires
current objects by age: Kopia still uses old ones.

Check it, then close the shell to forget the key:

```fish
mise x awscli@2 -- aws s3api get-object-lock-configuration \
    --bucket s0undy-home-ops
mise x awscli@2 -- aws s3api get-bucket-lifecycle-configuration \
    --bucket s0undy-home-ops
```

### 2. The keys

1. **Hexabyte:** create a second key with **Selected buckets**,
   `s0undy-home-ops` and **Write, no delete**. Keep the first one out of the
   cluster, or delete it.
2. **RustFS:** create the user `offsite` with the policy `offsite-ro`, see
   [RUSTFS.md](RUSTFS.md#users-and-policies).

### 3. The secret

Generate the password with `openssl rand -hex 32` and save it in the password
manager. Never change it: rclone could not read the older files.

Run `sops edit
kubernetes/apps/kopiur-system/offsite-backup/app/secret.sops.yaml` and replace
the example with:

```yaml
apiVersion: v1
kind: Secret
metadata:
  name: offsite-backup-secret
stringData:
  CRYPT_PASSWORD: <the password>
  RCLONE_CONFIG_HEXABYTE_ACCESS_KEY_ID: <the "Write, no delete" key>
  RCLONE_CONFIG_HEXABYTE_SECRET_ACCESS_KEY: <its secret key>
  RCLONE_CONFIG_RUSTFS_ACCESS_KEY_ID: offsite
  RCLONE_CONFIG_RUSTFS_SECRET_ACCESS_KEY: <the password of the RustFS user>
```

### 4. The first run

After the merge, do not wait for the night:

```sh
kubectl -n kopiur-system create job offsite-test-rustfs \
  --from=cronjob/offsite-backup-rustfs
kubectl -n kopiur-system create job offsite-test-nextcloud \
  --from=cronjob/offsite-backup-nextcloud
kubectl -n kopiur-system logs -f job/offsite-test-rustfs
```

Delete both jobs afterwards. `KubeJobFailed` fires when a run fails.

## Clean-up

Once a year, or when the bucket gets close to 100 GB:

1. In Hexabyte Cloud, change the key to **Read and write**.
2. Run both jobs once with `sync`, which deletes what is gone at home:

   ```sh
   for app in rustfs nextcloud; do
     kubectl -n kopiur-system create job "offsite-cleanup-$app" \
       --from="cronjob/offsite-backup-$app" --dry-run=client -o json \
       | jq '.spec.template.spec.containers[0].args[0]
           |= gsub("rclone copy"; "rclone sync")' \
       | kubectl apply -f -
   done
   ```

3. When they are done, change the key back to **Write, no delete** and delete
   the jobs.

The space is freed 30 days later. Until then the files can be brought back.

> [!WARNING]
> Check that RustFS and Nextcloud are healthy first. `sync` also deletes what
> is missing at home by mistake.

## Restoring

**Not tested against Hexabyte yet.** With the same `RCLONE_CONFIG_*` variables
as in the CronJob, and `RCLONE_CONFIG_CRYPT_PASSWORD` set to the output of
`rclone obscure`:

```sh
rclone copy crypt:cnpg rustfs:cnpg
rclone copy crypt:forgejo rustfs:forgejo
rclone copy hexabyte:s0undy-home-ops/kopiur rustfs:kopiur
rclone copy crypt:nextcloud <tank/Nextcloud>   # then chown -R 82:82
```

Writing to RustFS needs a user that may write. Continue with
[RUSTFS.md](RUSTFS.md#restoring).

## Sources

- Hexabyte:
  <https://hexabyte.se/en/docs/products/object-storage/access-keys/>,
  <https://hexabyte.se/en/docs/products/object-storage/object-lock/>,
  <https://hexabyte.se/en/docs/products/object-storage/features-and-limits/>
- rclone, the v1.76.1 docs: `docs/content/s3.md` and `docs/content/crypt.md`
