# AGENTS.md

This file provides guidance to AI coding agents when working with code in this repository. `CLAUDE.md` is a symlink to it.

## What this repo is

A GitOps monorepo for a self-hosted 3-node Talos Kubernetes cluster running on Proxmox. All three nodes are control-plane nodes that also run workloads, and `jit-talos-02` has the Intel iGPU that Jellyfin uses. There is no build or test suite — Flux watches the `kubernetes/` directory and applies whatever is committed to `main`. Changes take effect by merging to `main` (or `just kube reconcile` to force an immediate sync). Renovate opens PRs for dependency updates.

## Tooling and commands

CLI tools are pinned and installed with [mise](https://mise.jdx.dev) (`mise trust && mise install`). `.mise.toml` also sets the required env vars: `KUBECONFIG`, `TALOSCONFIG`, `SOPS_AGE_KEY_FILE` (age key at `./age.key`), and `JUST_UNSTABLE=1`.

**Important:** mise activates these tools per-directory, so `kubectl`, `talosctl`, `flux`, `sops`, `cilium`, `helm`, etc. are only on PATH when the working directory is inside the repo. Run all commands from there — in non-interactive shells where mise isn't activated, prefix commands with `mise exec --` (e.g. `mise exec -- kubectl get pods`).

Task runner is `just` (recipes in `.justfile`, modules in `*/mod.just`):

- `just kube reconcile` — force Flux to pull in Git changes
- `just talos diff` — show what a Talos config apply would change on the live cluster
- `just talos render` — render machine configs to `talos/output/` (gitignored) without applying
- `just talos apply-node <host|ip> [mode]` / `just talos apply` — apply Talos config after editing `talos/topf.yaml` or a patch
- `just talos upgrade-node <host|ip>` / `just talos upgrade-k8s` — upgrade Talos/Kubernetes to the versions pinned in `talos/topf.yaml`
- `just talos nodes` — list nodes with their stage, readiness, schematic and Talos version
- `just talos talosconfig` — regenerate `talos/talosconfig` from the SOPS-encrypted secrets bundle
- `just talos reset [full]` — reset nodes back to maintenance mode (destructive)
- `just kopiur status` / `snapshots` / `snapshot` / `restore <app> [ns]` — inspect and drive Kopiur PVC backups
- `just bootstrap talos` / `just bootstrap apps` — full cluster bootstrap from scratch (see `docs/BOOTSTRAP.md`)

Validate manifests locally with `kustomize build <dir>` and `kubeconform` (both installed via mise). Debugging flow: `flux get ks -A`, `flux get hr -A`, then `kubectl -n <ns> describe`/`logs` (see the Debugging section of `docs/BOOTSTRAP.md`).

## Git

- Never add an `Assisted-By:` trailer or any other AI attribution to commit messages, even though older commits have one.

## Architecture

### Flux structure

The entry point is `kubernetes/flux/cluster/ks.yaml`: a `cluster-apps` Flux Kustomization that applies `kubernetes/apps/` and patches **defaults into every child Kustomization** — SOPS decryption, HelmRelease install/upgrade remediation settings, and `retryInterval`/`timeout`. Don't repeat those settings in per-app manifests.

Every app follows the same three-level pattern:

```bash
kubernetes/apps/<namespace>/            # one directory per namespace
├── kustomization.yaml                  # namespace.yaml + each app's ks.yaml + sops component
├── namespace.yaml
└── <app>/
    ├── ks.yaml                         # Flux Kustomization pointing at ./app
    └── app/
        ├── kustomization.yaml
        ├── helmrelease.yaml
        └── ocirepository.yaml          # chart source (OCI)
```

- The namespace-level `kustomization.yaml` includes the `../../components/sops` component, which provides the `cluster-secrets` Secret to the namespace.
- App `ks.yaml` files use `postBuild.substituteFrom: cluster-secrets`, so manifests can reference variables like `${SECRET_DOMAIN}`.
- Every HelmRelease uses `chartRef` to an `OCIRepository` (there are no `HelmRepository` sources). Apps without an upstream chart use the bjw-s `app-template` chart; `kubernetes/apps/media/radarr` is the reference example.
- Other reusable components live in `kubernetes/components/`: `kopiur/secret` (namespace-level, Kopiur repository credentials), `kopiur/backup` (app-level in `ks.yaml`: PVC, snapshot policy/schedule and restore, parameterised by `${APP}`) and `dragonfly` (a per-app Dragonfly cluster).
- `wait`/`healthChecks` rule for `ks.yaml`: a Kustomization that anything `dependsOn` gets `wait: true` and no `healthChecks` (Flux ignores them when `wait` is set); every other Kustomization gets `wait: false` plus a `healthChecks` entry per HelmRelease in its path. `rook-ceph-cluster` is the documented exception.
- HTTPRoutes attach to the Envoy Gateway parentRefs `envoy-external` or `envoy-internal` in the `network` namespace; external-dns creates DNS records accordingly (Hostup for external, see `docs/HOSTUP.md`; UniFi/UDM Pro for internal).

### Secrets

SOPS + age, rules in `.sops.yaml`. Secret files are named `*.sops.yaml`; under `kubernetes/` and `bootstrap/` only `data`/`stringData` fields are encrypted. Edit with `sops edit <file>`. Never commit an unencrypted secret

### Storage and infra specifics

- Rook-Ceph runs in **external mode** — the Ceph cluster lives on the Proxmox hosts, not in Kubernetes (`kubernetes/apps/rook-ceph/`, import scripts in `scripts/`).
- CloudNativePG provides Postgres (`kubernetes/apps/databases/`), backed up via Barman Cloud.
- Talos node config is managed by [topf](https://postfinance.github.io/topf/): `talos/topf.yaml` (nodes, version pins, schematic) plus strategic-merge patches in `talos/all/`, `talos/control-plane/` and `talos/node/<hostname>/`, merged in that order. See `talos/README.md`. topf assembles configs in memory and pushes them over the Talos API — nothing is generated into the repo; `just talos render` writes them to the gitignored `talos/output/` for inspection. topf 0.6.x targets Talos v1.14.x, whose patches are multi-document (`apiVersion: v1alpha1` + `kind:`) rather than a single `machine:`/`cluster:` v1alpha1 block — only `machine.certSANs` and `cluster.etcd` remain in the old form.
- `vps/` holds the Docker Compose stacks for the VPS (Caddy, the towonel hub/edge, the blog and CrowdSec, see `docs/TOWONEL.md`, the Stalwart mail server, see `docs/MAIL.md`, the media server for Nextcloud Talk, see `docs/TALK.md`, and vlagent and vmagent, which send logs and metrics to the cluster). [doco-cd](https://doco.cd) on the VPS polls `main` and auto-discovers one stack per directory under `vps/`, itself included; a stack's own `.doco-cd.yml` overrides the settings in `vps/.doco-cd.yml`. Secrets there are `*.sops.env`, encrypted to the cluster key and the VPS key (`vps/age.key`, gitignored).
- `bootstrap/helmfile.d/` contains the ordered installs used only during initial bootstrap: `00-crds.yaml` (CRDs from external-dns, Envoy Gateway, prometheus-operator-crds and grafana-operator) and `01-apps.yaml` (Cilium, CoreDNS, Spegel, cert-manager, flux-operator, flux-instance).
