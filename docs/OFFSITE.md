# Off-site backup

Two weekly CronJobs copy the data on the NAS to
[Hexabyte](https://hexabyte.se/en/docs/products/object-storage/) in Umeå, with
rclone. They are in `kubernetes/apps/kopiur-system/offsite-backup/`.

| CronJob | Sundays at | From | To, in the bucket `s0undy-home-ops` |
| --- | --- | --- | --- |
| `offsite-backup-rustfs` | 05:00 | RustFS: `cnpg`, `forgejo` | `crypt/`, encrypted by rclone |
| | | RustFS: `kopiur` | `kopiur/`, as it is, Kopia has encrypted it |
| `offsite-backup-nextcloud` | 05:30 | `tank/Nextcloud`, without the logs | `crypt/`, encrypted by rclone |

- **Not included:** the datasets Media, PVE and Windows, and the mail on the
  VPS, see [MAIL.md](MAIL.md).
- **Files changed or deleted at home** can be brought back for 90 days, see
  [Undoing a sync](#undoing-a-sync). After that they are removed for good.
- **The key in the cluster cannot remove anything for good.** A leaked key can
  hide or overwrite files, which leaves 90 days to notice.
- **The Nextcloud job fails after deleting 500 files,** in case the folder is
  empty by mistake. If they were meant to go, the next runs delete the rest.
- **Price:** SEK 6.60 a month excluding VAT for up to 100 GB, then SEK 66 per
  TB. It should level out at 40-45 GB, old versions included.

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
      "NoncurrentVersionExpiration":{"NoncurrentDays":90},
      "AbortIncompleteMultipartUpload":{"DaysAfterInitiation":7}}]}'
```

The lifecycle rule only removes old versions. Never add one that expires
current objects by age: Kopia still uses old ones.

### 2. The keys

1. **Hexabyte:** create a second key with **Selected buckets**,
   `s0undy-home-ops` and **Read and write**. Keep the first one out of the
   cluster: it can remove the policy below.
2. **RustFS:** create the user `offsite` with the policy `offsite-ro`, see
   [RUSTFS.md](RUSTFS.md#users-and-policies).

### 3. The policy

It stops every key from removing old versions, and from changing the settings
from step 1. In the same shell as there:

```fish
set policy (mise x awscli@2 -- aws s3api get-bucket-policy \
    --bucket s0undy-home-ops --query Policy --output text | jq -c '
    .Statement |= (map(select(.Sid != "KeepOldVersions")) + [{
      Sid: "KeepOldVersions", Effect: "Deny", Principal: "*",
      Action: ["s3:DeleteObjectVersion", "s3:BypassGovernanceRetention",
        "s3:PutBucketVersioning", "s3:PutBucketObjectLockConfiguration",
        "s3:PutLifecycleConfiguration"],
      Resource: ["arn:aws:s3:::s0undy-home-ops",
        "arn:aws:s3:::s0undy-home-ops/*"]}])')
mise x awscli@2 -- aws s3api put-bucket-policy \
    --bucket s0undy-home-ops --policy "$policy"
```

> [!WARNING]
> Never replace or delete the whole policy. Hexabyte keeps the access of the
> limited keys in it, in the statements that start with `hbkey-`.

- **After changing a key in Hexabyte Cloud,** check that `KeepOldVersions` is
  still there. Hexabyte may write the policy again.
- **To change a setting from step 1,** run the command without the part from
  `+ [{` to `}]`, make the change and run it in full again.

Check it, then close the shell to forget the key:

```fish
mise x awscli@2 -- aws s3api get-object-lock-configuration \
    --bucket s0undy-home-ops
mise x awscli@2 -- aws s3api get-bucket-lifecycle-configuration \
    --bucket s0undy-home-ops
mise x awscli@2 -- aws s3api get-bucket-policy --bucket s0undy-home-ops
```

### 4. The secret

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
  RCLONE_CONFIG_HEXABYTE_ACCESS_KEY_ID: <the "Read and write" key>
  RCLONE_CONFIG_HEXABYTE_SECRET_ACCESS_KEY: <its secret key>
  RCLONE_CONFIG_RUSTFS_ACCESS_KEY_ID: offsite
  RCLONE_CONFIG_RUSTFS_SECRET_ACCESS_KEY: <the password of the RustFS user>
```

### 5. The first run

After the merge, do not wait for Sunday:

```sh
kubectl -n kopiur-system create job offsite-test-rustfs \
  --from=cronjob/offsite-backup-rustfs
kubectl -n kopiur-system create job offsite-test-nextcloud \
  --from=cronjob/offsite-backup-nextcloud
kubectl -n kopiur-system logs -f job/offsite-test-rustfs
```

Delete both jobs afterwards. `KubeJobFailed` fires when a run fails.

## Undoing a sync

`--s3-version-at` shows the bucket as it was at a point in time, up to 90 days
back. Use it with any of the commands under [Restoring](#restoring):

```sh
rclone copy crypt:nextcloud/<folder> <target> --s3-version-at 2027-01-02T20:00:00Z
```

If something destroys files at home, suspend both CronJobs first, so that the
next run does not hide the good copies:

```sh
kubectl -n kopiur-system patch cronjob offsite-backup-rustfs \
  -p '{"spec":{"suspend":true}}'
kubectl -n kopiur-system patch cronjob offsite-backup-nextcloud \
  -p '{"spec":{"suspend":true}}'
```

## Restoring

Tested on 2027-01-02, straight from Hexabyte:

| Data | Result |
| --- | --- |
| Postgres | a new cluster was up in under 3 minutes, with all 732 tables and the data up to the last copied WAL file |
| Kopiur | Prowlarr's volume restored, every file in the newest snapshot of all 7 apps read without errors |
| Nextcloud | 5 random files were identical |
| Forgejo's packages | only compared with RustFS, all checksums match |

### Back into RustFS

For a new NAS. **Not run in full.** It needs the same `RCLONE_CONFIG_*` variables
as the CronJob, and `RCLONE_CONFIG_CRYPT_PASSWORD` set to the output of
`rclone obscure`:

```sh
rclone copy crypt:cnpg rustfs:cnpg
rclone copy crypt:forgejo rustfs:forgejo
rclone copy hexabyte:s0undy-home-ops/kopiur rustfs:kopiur
rclone copy crypt:nextcloud <tank/Nextcloud>   # then chown -R 82:82
```

Writing to RustFS needs a user that may write. Continue with
[RUSTFS.md](RUSTFS.md#restoring).

### Kopiur without RustFS

Kopia can read the bucket itself, with the Hexabyte key in
`AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`, and `KOPIA_PASSWORD`:

```sh
kopia repository connect s3 --readonly --bucket=s0undy-home-ops \
  --prefix=kopiur/ --endpoint=s3.hexabyte.se --region=ume1
kopia snapshot list --all
kopia snapshot restore <id> <target>
```

### Postgres without RustFS

CloudNativePG cannot read what rclone has encrypted. A temporary pod decrypts it
and serves it as S3, read-only:

```sh
key=$(openssl rand -hex 24)
kubectl -n kopiur-system create secret generic offsite-restore-test \
  --from-literal=AUTH="restoretest,$key"
kubectl -n databases create secret generic offsite-restore-test \
  --from-literal=S3_ACCESS_KEY=restoretest --from-literal=S3_SECRET_KEY="$key"

kubectl -n kopiur-system get cronjob offsite-backup-rustfs -o json | jq '
  .spec.jobTemplate.spec.template.spec as $spec | {
    apiVersion: "v1", kind: "Pod",
    metadata: {name: "offsite-restore-test", labels: {app: "offsite-restore-test"}},
    spec: ($spec
      | .containers[0].args = ["set -eu
          export RCLONE_CONFIG_CRYPT_PASSWORD=\"$(printf %s \"$CRYPT_PASSWORD\" | rclone obscure -)\"
          exec rclone serve s3 crypt: --read-only --include \"/cnpg/**\" \\
            --addr :8080 --auth-key \"$AUTH\" --cache-dir /tmp"]
      | .containers[0].envFrom += [{secretRef: {name: "offsite-restore-test"}}]
      | .containers[0].volumeMounts = [{name: "tmp", mountPath: "/tmp"}]
      | .volumes = [{name: "tmp", emptyDir: {}}])
  }' | kubectl -n kopiur-system apply -f -
kubectl -n kopiur-system expose pod offsite-restore-test --port 8080
```

Create this `ObjectStore`, and then the cluster from
[Testing Postgres](RUSTFS.md#testing-postgres) with
`barmanObjectName: offsite-restore-test`:

```yaml
apiVersion: barmancloud.cnpg.io/v1
kind: ObjectStore
metadata:
  name: offsite-restore-test
  namespace: databases
spec:
  configuration:
    destinationPath: s3://cnpg/
    endpointURL: http://offsite-restore-test.kopiur-system.svc.cluster.local:8080
    s3Credentials:
      accessKeyId:
        name: offsite-restore-test
        key: S3_ACCESS_KEY
      secretAccessKey:
        name: offsite-restore-test
        key: S3_SECRET_KEY
    wal:
      compression: zstd
    data:
      compression: gzip
```

Afterwards, delete the cluster, the `ObjectStore`, the pod, the service and both
secrets.

## Sources

- Hexabyte:
  <https://hexabyte.se/en/docs/products/object-storage/access-keys/>,
  <https://hexabyte.se/en/docs/products/object-storage/object-lock/>,
  <https://hexabyte.se/en/docs/products/object-storage/features-and-limits/>
- rclone, the v1.76.1 docs: `docs/content/s3.md` and `docs/content/crypt.md`
