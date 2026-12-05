#!/usr/bin/env bash
# Reads the Grafana URL and MCP token from the cluster at start-up, so neither
# the domain (a SOPS secret) nor the token has to be stored in .mcp.json.
set -Eeuo pipefail

host=$(kubectl -n o11y get httproute grafana-httproute \
    -o jsonpath='{.spec.hostnames[0]}')
token=$(kubectl -n o11y get secret grafana-mcp-token \
    -o jsonpath='{.data.token}' | base64 -d)

export GRAFANA_URL="https://${host}"
export GRAFANA_SERVICE_ACCOUNT_TOKEN="${token}"
exec mcp-grafana --disable-write --usage-stats=disabled "$@"
