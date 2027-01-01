#!/usr/bin/env bash
# Installs ProdLeash from the Helm chart next to the demo shop, with a throwaway database.
# Usage: deploy/kind/install.sh access.yaml [more helm options]     Needs deploy/kind/shop.sh first.
set -euo pipefail
access=$(realpath "$1"); shift
cd "$(dirname "$0")/../.."
context=$(kubectl config current-context)
case "$context" in kind-*) ;; *) echo "refusing: $context is not a kind cluster" >&2; exit 1 ;; esac

kubectl create namespace prodleash --dry-run=client -o yaml | kubectl apply -f -
password=$(openssl rand -hex 16)
kubectl create secret generic prodleash-db -n prodleash --from-literal=password="$password"
kubectl create secret generic prodleash -n prodleash --from-file=access.yaml="$access" \
  --from-literal=database-url="postgresql://postgres:$password@prodleash-db:5432/postgres" \
  --from-literal=session-secret="$(openssl rand -hex 32)"
kubectl apply -n prodleash -f deploy/kind/database.yaml
helm install prodleash "${CHART:-deploy/helm/prodleash}" -n prodleash -f "${TARGETS:-config/targets.kind.yaml}" \
  --set gateway.allowHttp=true --set prometheus.url=http://prometheus.monitoring:9090 --wait --timeout 4m "$@"
