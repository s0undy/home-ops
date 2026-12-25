# VictoriaMetrics

Metrics, alerting and logs run on one
[victoria-metrics-k8s-stack](https://docs.victoriametrics.com/helm/victoria-metrics-k8s-stack/)
release in `o11y`, which replaces kube-prometheus-stack and the two
standalone VictoriaLogs charts.

| Stage | What | Status |
| --- | --- | --- |
| 1 | VictoriaMetrics next to Prometheus | Live since 2026-12-24 |
| 2 | Grafana, Kromgo and Homepage read from it | Done |
| 4 | Logs move into the same release | Done |
| 3 | Remove kube-prometheus-stack | **To do** from 2027-01-07 |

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
- VMAgent accepts scrapes up to 32 MiB. The API server returns about 15.6 MB,
  close to the 16 MiB default.
- Metrics and logs are kept for 90 days, on 50Gi each. Metrics are not backed
  up.
- The chart's sync job downloads dashboards, and from stage 3 rules, from the
  upstream `main`/`master` branches. They can change without a Renovate PR.
- Alertmanager has only the default `blackhole` receiver. Adding real ones is a
  separate task.

| Service in `o11y` | Port | URL |
| --- | --- | --- |
| `vmsingle-victoria-metrics` | 8428 | `vmetrics.${SECRET_DOMAIN}` |
| `vlsingle-victoria-metrics` | 9428 | `vlogs.${SECRET_DOMAIN}` |
| `vmalertmanager-victoria-metrics` | 9093 | from stage 3 |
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
- After a week, check how full the `vmsingle-victoria-metrics` volume is.
  Prometheus needed 32 GB for 30 days. Grow the claim if 90 days will not fit.

## Stage 2: consumers

- Grafana's `prometheus` and `alertmanager` datasources keep their names. The
  first gets the UID `VictoriaMetrics`, which the chart's dashboards expect.
- Until stage 3, `alertmanager.${SECRET_DOMAIN}` is still the old Alertmanager,
  while Grafana and the counts on Homepage use the new one. Silence alerts from
  Grafana.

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
  VictoriaLogs dashboard goes away. Those from kube-prometheus stay off until
  stage 3: the old stack still installs them under the same UIDs.

Check in Grafana that logs from before the change are still there, and that new
ones arrive from all four nodes, `jit-talos-04` included.

## Stage 3: remove kube-prometheus-stack

**Do this from 2027-01-07**, 14 days after stage 1, in one pull request. VictoriaMetrics
then has 14 days of history. The older 16 days in Prometheus are dropped, not
imported.

### Before

- [ ] The checks of stages 1, 2 and 4 pass.
- [ ] Save the output of `count by (job) (up)` to compare with afterwards.

### Change

- [ ] Delete `kubernetes/apps/o11y/kube-prometheus-stack/` and its line in
  `kubernetes/apps/o11y/kustomization.yaml`.
- [ ] In `kubernetes/apps/o11y/victoria-metrics/app/helmrelease.yaml`, remove
  `defaultDashboards.sources` and everything that is set to `enabled: false`,
  except `grafana`. Then add the values below.
- [ ] Do not carry over the old `fullnameOverride`s for node-exporter and
  kube-state-metrics. With the same names, uninstalling the old release could
  delete the new exporters.
- [ ] In `bootstrap/helmfile.d/00-crds.yaml`, replace `kube-prometheus-stack`
  with `oci://ghcr.io/prometheus-community/charts/prometheus-operator-crds`, at
  the version in `prometheus-operator-crds/app/ocirepository.yaml`.
- [ ] Replace the remaining mentions in `AGENTS.md`,
  `docs/PROXMOX-MONITORING.md`, `docs/TRUENAS-MONITORING.md` and the comment in
  Homepage's `services.yaml`. Find them with
  `rg -i 'kube-prometheus-stack|prometheus\.\$'`.

```yaml
external:
  grafana:
    host: https://grafana.${SECRET_DOMAIN}
    datasource: prometheus
alertmanager: # merge with the existing block
  route:
    enabled: true
    annotations:
      # Defined statically in homepage's services.yaml instead, because the
      # prometheusmetric widget needs a nested metrics array.
      gethomepage.dev/enabled: "false"
    hostnames:
      - alertmanager.${SECRET_DOMAIN}
    parentRefs:
      - name: envoy-internal
        namespace: network
        sectionName: https
kubeControllerManager:
  vmScrape:
    spec:
      endpoints:
        - bearerTokenFile: /var/run/secrets/kubernetes.io/serviceaccount/token
          port: http-metrics
          scheme: https
          tlsConfig:
            insecureSkipVerify: true
kubeScheduler:
  vmScrape:
    spec:
      endpoints:
        - bearerTokenFile: /var/run/secrets/kubernetes.io/serviceaccount/token
          port: http-metrics
          scheme: https
          tlsConfig:
            insecureSkipVerify: true
kubeEtcd:
  service:
    port: 2381
    targetPort: 2381
    selector:
      component: kube-apiserver # etcd runs on control plane nodes
  vmScrape:
    spec:
      endpoints:
        - port: http-metrics
          scheme: http
kube-state-metrics: # peaked at 151 MiB in the old stack
  resources:
    requests:
      cpu: 10m
      memory: 160Mi
    limits:
      memory: 512Mi
prometheus-node-exporter: # peaked at 35 MiB in the old stack
  resources:
    requests:
      cpu: 10m
      memory: 48Mi
    limits:
      memory: 128Mi
kubelet:
  vmScrape:
    spec:
      # Replaces the chart's list, which copies every node label onto each series
      relabelConfigs:
        - sourceLabels: [__metrics_path__]
          targetLabel: metrics_path
        - targetLabel: job
          replacement: kubelet
```

These values were rendered with chart 0.101.0 and pass its CRD schemas. Render
them again if the chart has moved on.

The new node-exporter pods stay `Pending` until the old ones release port 9100,
so expect a short gap in node metrics.

### After

- [ ] The CRDs are still there: `kubectl get crd | rg monitoring.coreos.com`
  lists 10.
- [ ] `count by (job) (up)` matches the saved list, apart from the
  `kube-prometheus-stack-*` jobs, which go away, and `coredns`, which the new
  chart calls `core-dns`.
- [ ] `cluster:node_cpu:ratio_rate5m` returns a value. The CPU badge uses it.
- [ ] The query for rule errors from stage 1 returns nothing.

Then clean up what the uninstall leaves behind. **This deletes the old metrics
for good:**

```sh
kubectl -n o11y delete pvc \
  prometheus-kube-prometheus-stack-db-prometheus-kube-prometheus-stack-0 \
  alertmanager-kube-prometheus-stack-db-alertmanager-kube-prometheus-stack-0
kubectl -n kube-system delete service kube-prometheus-stack-kubelet
```

Finally, set the status at the top of this page and remove this stage.
