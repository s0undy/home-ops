# 🚀 Bootstrap & Maintenance

A runbook for bringing this cluster up from scratch and keeping it maintained. Assumes the repository is already cloned and the nodes are booted into Talos maintenance mode.

## 📋 Table of Contents

- [Prerequisites](#-prerequisites)
- [Cloudflare configuration](#-cloudflare-configuration)
- [VPS (towonel)](#-vps-towonel)
- [Bootstrap the cluster](#-bootstrap-the-cluster)
- [GitHub webhook](#-github-webhook)
- [Talos & Kubernetes maintenance](#️-talos--kubernetes-maintenance)
- [Debugging](#-debugging)

## 🔧 Prerequisites

1. **Install** the [Mise CLI](https://mise.jdx.dev/getting-started.html#installing-mise-cli) on your workstation.

2. **Activate** Mise in your shell by following the [activation guide](https://mise.jdx.dev/getting-started.html#activate-mise).

3. Use `mise` to install the **required** CLI tools:

    ```sh
    mise trust
    pip install pipx
    mise install
    ```

4. Use [Homebrew](https://brew.sh) to install [flate](https://github.com/home-operations/flate) and [yayamlls](https://github.com/home-operations/yayamlls) for the editor tooling:

    📍 _yayamlls is the YAML language server used by the VSCode setup (see `.vscode/settings.json`), and flate is the Flux renderer it uses to render `HelmRelease` and `Kustomization` resources inline (configured in `.yayamlls.yaml`)._

    ```sh
    brew install --cask home-operations/tap/flate home-operations/tap/yayamlls
    ```

## ☁️ Cloudflare configuration

> [!WARNING]
> If any of the commands fail with `command not found` or `unknown command` it means `mise` is either not installed, activated, or configured incorrectly.

1. Create a Cloudflare API token for use with external-dns and cert-manager by reviewing the official [documentation](https://developers.cloudflare.com/fundamentals/api/get-started/create-token/) and following the instructions below.

   - Click the blue `Use template` button for the `Edit zone DNS` template.
   - Name your token `kubernetes`.
   - Limit the permissions to a specific zone resource, then click `Continue to Summary` and `Create Token`.
   - **Save this token somewhere safe**, you will need it later on.

## 🌍 VPS (towonel)

Public traffic reaches the cluster through [towonel](https://towonel.dev/docs/): on a VPS (`hub.${SECRET_DOMAIN}`), Caddy receives TLS on `:443` and hands it to the towonel edge, which passes it, unterminated, to `envoy-external` over a tunnel the in-cluster agent dials out. The VPS is deployed by [doco-cd](https://doco.cd) from `vps/` and lives independently of the cluster.

- **Rebuilding only the cluster:** nothing to do. The agent reads its invite token from `kubernetes/apps/network/towonel-agent/app/secret.sops.yaml` and redeems it on every start, so a fresh cluster reconnects as long as the hub keeps its `/data` volume.
- **Setting up a new VPS:** follow [Setting up the VPS](TOWONEL.md#setting-up-the-vps) (Docker, firewall, the hand-made `hub` A/AAAA records, the VPS age key and a one-off doco-cd bootstrap). A new hub needs a new invite, so update the agent's secret afterwards ([Connecting the agent](TOWONEL.md#connecting-the-agent)).

## 🥾 Bootstrap the cluster

1. Install Talos onto the nodes (generates secrets, applies config, bootstraps etcd and fetches the kubeconfig):

    ```sh
    just bootstrap talos
    ```

2. Install Cilium, CoreDNS, Spegel, Flux and sync the cluster to the repository state:

    ```sh
    just bootstrap apps
    ```

3. Watch the rollout of the cluster happen:

    ```sh
    kubectl get pods --all-namespaces --watch
    ```

## 🪝 GitHub webhook

By default Flux will periodically check the git repository for changes. To have Flux reconcile on `git push` you must configure GitHub to send `push` events to Flux.

1. Obtain the webhook path:

   📍 _Hook id and path should look like `/hook/12ebd1e363c641dc3c2e430ecf3cee2b3c7a5ac9e1234506f6f5f3ce1230e123`_

    ```sh
    kubectl -n flux-system get receiver github-webhook --output=jsonpath='{.status.webhookPath}'
    ```

2. Piece together the full URL with the webhook path appended:

    ```text
    https://flux-webhook.${cloudflare_domain}/hook/12ebd1e363c641dc3c2e430ecf3cee2b3c7a5ac9e1234506f6f5f3ce1230e123
    ```

3. Navigate to the repository settings on GitHub. Under **Settings → Webhooks** press **Add webhook**. Fill in the webhook URL and the token from `github-push-token.txt`, set Content type to `application/json`, choose **Just the push event**, and save.

## 🛠️ Talos & Kubernetes maintenance

### ⚙️ Updating Talos node configuration

> [!TIP]
> Ensure you have updated `topf.yaml` and any patches with your updated configuration. In some cases you **not only need to apply the configuration but also upgrade Talos** to apply the new configuration.

There is no separate generate step — topf builds the machine configs and pushes them in one go.

```sh
# Review what would change on the live cluster
just talos diff

# Apply the config to a node (mode defaults to auto)
just talos apply-node <node> [mode]
# e.g. just talos apply-node jit-talos-01 auto
#      just talos apply-node 10.0.100.11 auto   (an IP works too)

# Or apply to every node, one control plane at a time
just talos apply
```

```sh
# Render the machine configs to talos/output/ for inspection, without applying
just talos render
```

### ⬆️ Updating Talos and Kubernetes versions

> [!TIP]
> Ensure the `talosVersion` and `kubernetesVersion` in `topf.yaml` are set to the versions you wish to upgrade to.

> [!IMPORTANT]
> topf v0.x supports **Talos v1.13.x only**. A Talos minor upgrade beyond that needs a topf release that supports it first.

```sh
# Upgrade a single node to a newer Talos version (cordons and drains first)
just talos upgrade-node <node>
# e.g. just talos upgrade-node jit-talos-01
```

```sh
# Upgrade the cluster to a newer Kubernetes version
just talos upgrade-k8s
```

### ➕ Adding a node to the cluster

Keep in mind it is recommended to have an **odd number** of control plane nodes for quorum reasons. You don't need to re-bootstrap the cluster to add new nodes.

1. **Prepare the new node**: boot it into Talos maintenance mode.

2. **Get the node information**: while the node is in maintenance mode, retrieve the disk and MAC address information needed for configuration:

   ```sh
   talosctl get disks -n <ip> --insecure
   talosctl get links -n <ip> --insecure
   ```

3. **Update the configuration**: read the [topf](https://postfinance.github.io/topf/) documentation, then

   - add the node to the `nodes:` list in `talos/topf.yaml` (`host`, `ip`, `role`), and
   - create `talos/node/<hostname>/` with a `00-hostname.yaml` (`HostnameConfig`) and a
     `50-network.yaml` carrying the node's `LinkAliasConfig`/`LinkConfig`/`Layer2VIPConfig`
     documents, using the disk and MAC addresses from step 2. Copy an existing node's
     directory as a starting point.

   > [!WARNING]
   > The `00-hostname.yaml` patch is not optional. topf's `host` field is only used for display
   > and node selection — without a `HostnameConfig` the node names itself `talos-<random>`.

4. **Review and apply the configuration**:

   ```sh
   just talos diff
   just talos apply-node <node>
   # e.g. just talos apply-node jit-talos-04
   ```

   The node should join the cluster automatically and workloads will be scheduled once it reports as ready.

### 💥 Resetting nodes

> [!CAUTION]
> This destroys the cluster and resets the nodes back to maintenance mode.

```sh
just talos reset
```

## 🐛 Debugging

A general guide for debugging an issue with a resource or application — for example, when a workload is not showing up or a pod is stuck in `CrashLoopBackOff` or `Pending`. These steps help locate the problem, not fix it, as the cause could be one of many things.

1. Check if the Flux resources are up-to-date and in a ready state:

   📍 _Run `just kube reconcile` to force Flux to sync the Git repository state._

    ```sh
    flux get sources git -A
    flux get ks -A
    flux get hr -A
    ```

2. Check for the pod of the workload you are debugging:

    ```sh
    kubectl -n <namespace> get pods -o wide
    ```

3. Check the logs of the pod if it's there:

    ```sh
    kubectl -n <namespace> logs <pod-name> -f
    ```

4. If a resource exists, describe it to see what problems it might have:

    ```sh
    kubectl -n <namespace> describe <resource> <name>
    ```

5. Check the namespace events:

    ```sh
    kubectl -n <namespace> get events --sort-by='.metadata.creationTimestamp'
    ```
