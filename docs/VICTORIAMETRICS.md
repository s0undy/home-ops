# VictoriaMetrics

Metrics, alerting and logs run on one
[victoria-metrics-k8s-stack](https://docs.victoriametrics.com/helm/victoria-metrics-k8s-stack/)
release in `o11y`, which replaced kube-prometheus-stack and the two
standalone VictoriaLogs charts.

| Stage | What | Status |
| --- | --- | --- |
| 1 | VictoriaMetrics next to Prometheus | Live since 2026-12-24 |
| 2 | Grafana, Kromgo and Homepage read from it | Done |
| 4 | Logs move into the same release | Done |
| 3 | Remove kube-prometheus-stack | Done on 2026-12-27 |

Deploy the stages one at a time, in the order of the table, and run the checks
of each before the next.

## How it fits together

```text
ServiceMonitor, PodMonitor, ScrapeConfig, PrometheusRule
        │ converted by the VictoriaMetrics operator
        ▼
VMAgent ──▶ VMSingle ◀── Grafana, Kromgo, Homepage
               ▲
            VMAlert ──▶ VMAlertmanager (no receivers yet)
               ▼
VLAgent ──▶ VLSingle ◀── Grafana
```

- Apps keep using the `monitoring.coreos.com` kinds, whose CRDs come from
  `prometheus-operator-crds`. The operator
  [converts](https://docs.victoriametrics.com/operator/integrations/prometheus/)
  them and removes the copy when the original is deleted.
- The converter drops `jobName` from a `ScrapeConfig`. Set `job` with a
  relabeling instead, or alerts that match on it silently stop working.
- RustFS on the NAS pushes its metrics to `vmetrics.${SECRET_DOMAIN}` instead of
  being scraped, see [RUSTFS.md](RUSTFS.md#metrics). A login on that hostname
  would stop them.
- VMAgent accepts scrapes up to 32 MiB. The API server returns about 15.6 MB,
  close to the 16 MiB default.
- Metrics and logs are kept for 90 days, metrics on 75Gi and logs on 50Gi.
  Metrics start on 2026-12-24 and are not backed up.
- The chart's sync job downloads dashboards and rules from the upstream
  `main`/`master` branches. They can change without a Renovate PR.
- Alertmanager has only the default `blackhole` receiver, see
  [#1386](https://github.com/s0undy/home-ops/issues/1386).

| Service in `o11y` | Port | URL |
| --- | --- | --- |
| `vmsingle-victoria-metrics` | 8428 | `vmetrics.${SECRET_DOMAIN}` |
| `vlsingle-victoria-metrics` | 9428 | `vlogs.${SECRET_DOMAIN}` |
| `vmalertmanager-victoria-metrics` | 9093 | `alertmanager.${SECRET_DOMAIN}` |
| `vmalert-victoria-metrics` | 8080 | proxied by VMSingle |

## Signing in to VictoriaLogs

VictoriaLogs has no login, so Envoy sends visitors to `vlogs.${SECRET_DOMAIN}`
through Authentik first (`securitypolicy-vlogs.yaml`). Grafana and the
collectors use the Service inside the cluster and are not affected. Scripts
cannot use the hostname any more; use `kubectl port-forward` instead.

The Authentik side is set up by hand, **before** the policy is deployed:

1. Read the client ID and secret:

   ```sh
   sops decrypt kubernetes/apps/o11y/victoria-metrics/app/secret-vlogs-oidc.sops.yaml
   ```

2. In Authentik, create an application with the slug `victorialogs` and an
   OAuth2/OpenID provider: client type Confidential, the client ID and secret
   from step 1, and the strict redirect URI
   `https://vlogs.${SECRET_DOMAIN}/oauth2/callback`.
3. Bind the application to the group or users who may read the logs. **Without
   a binding, every Authentik user can.**

To check, open `vlogs.${SECRET_DOMAIN}` in a private window: it asks for a
login, and refuses a user without a binding.

## Stage 1: next to Prometheus

- Adds `prometheus-operator-crds` and `victoria-metrics`, and moves the Ceph and
  Proxmox scrape configs, the Proxmox rules and the OOM rule to the latter.
- The chart's own scrapes, exporters and rules stay off. They would duplicate
  the converted ones, and a second node-exporter cannot bind port 9100.

Checks:

```sh
flux get ks -n o11y
kubectl -n o11y get vmsingle,vmagent,vmalert,vmalertmanager
```

- `count by (job) (up)` returns the same jobs on `vmetrics.${SECRET_DOMAIN}` as
  in Prometheus, including `ceph`, `proxmox`, `proxmox-node` and `truenas`.
- `up == 0` returns nothing that is not also down in Prometheus.
- This returns nothing. Skip the first 10 minutes after a start, when vmalert
  logs a few errors until VMSingle is ready:
  `sum(increase({__name__=~"vmalert_(alerting|recording)_rules_errors_total"}[10m])) > 0`

## Stage 2: consumers

- Grafana's `prometheus` and `alertmanager` datasources keep their names. The
  first gets the UID `VictoriaMetrics`, which the chart's dashboards expect.

Check the dashboards, the README badges and the Alertmanager tile on Homepage.
To roll back, revert the change.

## Stage 4: logs

- VLSingle takes over the old volume, `server-volume-victoria-logs-0`, so the
  logs are kept. The claim is now declared in Git with pruning disabled.
- VLAgent uses the old collector's directory on the nodes,
  `/var/lib/vl-collector`, and continues from its checkpoints.
- The VLSingle pod waits until the old one has released the volume. Logs written
  in the meantime are collected afterwards.
- The chart's dashboards are turned on here, because the old chart's
  VictoriaLogs dashboard goes away. Those from kube-prometheus followed
  in stage 3, because the old stack installed them under the same UIDs.

Check in Grafana that logs from before the change are still there, and that new
ones arrive from all four nodes, `jit-talos-04` included.

## Stage 3: remove kube-prometheus-stack

- The chart's own scrapes, exporters, rules and dashboards take over. The
  exporters do not reuse the old names, so uninstalling the old release cannot
  delete them.
- The uninstall got stuck: the old operator was deleted before it had removed
  its finalizers, so Prometheus and Alertmanager kept running. Prometheus held
  the memory that a new node-exporter pod needed, and the upgrade was rolled
  back. Kubernetes and node metrics are patchy from about 18:45 to 19:17 that
  day. This solved it:

  ```sh
  for kind in prometheuses alertmanagers; do
    kubectl -n o11y patch $kind.monitoring.coreos.com kube-prometheus-stack \
      --type=merge -p '{"metadata":{"finalizers":null}}'
  done
  flux reconcile hr victoria-metrics -n o11y --reset
  ```

- The CoreDNS job is now called `core-dns` instead of `coredns`.
- The API server and cAdvisor scrapes drop series that take a lot of space. The
  two p99 latency panels of the API Server dashboard are empty because of it.

Checks:

- `kubectl get crd | rg monitoring.coreos.com` still lists 10.
- `cluster:node_cpu:ratio_rate5m` returns a value. The CPU badge uses it.
- `count({__name__=~"(apiserver|etcd)_request_duration_seconds_bucket",job="apiserver"})`
  returns nothing. Without `job`, it also counts metrics-server's own series.
- The query for rule errors from stage 1 returns nothing.

Then clean up what the uninstall leaves behind. **This deletes the old metrics
for good:**

```sh
kubectl -n o11y delete pvc \
  prometheus-kube-prometheus-stack-db-prometheus-kube-prometheus-stack-0 \
  alertmanager-kube-prometheus-stack-db-alertmanager-kube-prometheus-stack-0
kubectl -n kube-system delete service kube-prometheus-stack-kubelet
kubectl -n o11y delete secret kube-prometheus-stack-admission
```
