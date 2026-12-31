#!/usr/bin/env bash
# Sets up the demo on the current kind cluster and writes the planner's connection settings.
# Refuses to touch any cluster that is not kind.
set -euo pipefail
cd "$(dirname "$0")/../.."
context=$(kubectl config current-context)
case "$context" in kind-*) ;; *) echo "refusing: $context is not a kind cluster" >&2; exit 1 ;; esac

kubectl apply -f deploy/prodleash/planner.yaml -f deploy/kind/prometheus.yaml
for namespace in shop-prod shop-dev; do
  kubectl create namespace "$namespace" --dry-run=client -o yaml | kubectl apply -f -
  kubectl apply -n "$namespace" -f deploy/kind/shop.yaml
done
kubectl apply -n shop-prod -f deploy/kind/shopper.yaml
for namespace in shop-prod shop-dev; do
  kubectl rollout status -n "$namespace" deployment/orders --timeout=180s
  kubectl rollout status -n "$namespace" statefulset/orders-db --timeout=180s
done
kubectl rollout status -n monitoring deployment/prometheus --timeout=180s
kubectl exec -n shop-prod orders-db-0 -- psql -U postgres -qc \
  "create table if not exists orders as select g as id, 'customer ' || g as customer from generate_series(1, 1000) g"

umask 077
mkdir -p .local
kubectl config view --raw --minify -o jsonpath='{.clusters[0].cluster.certificate-authority-data}' | base64 -d > .local/ca.crt
kubectl create token planner -n prodleash --duration=2h > .local/planner.token
cat > .local/planner.env <<ENV
export PRODLEASH_KUBE_URL=$(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}')
export PRODLEASH_KUBE_CA_FILE=$PWD/.local/ca.crt
export PRODLEASH_KUBE_TOKEN_FILE=$PWD/.local/planner.token
export PRODLEASH_PROMETHEUS_URL=http://127.0.0.1:9090
ENV
echo "ready: run 'kubectl port-forward -n monitoring service/prometheus 9090' and '. .local/planner.env'"
