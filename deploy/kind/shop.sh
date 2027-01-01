#!/usr/bin/env bash
# Starts the demo shop on the current kind cluster: busy production, idle dev, Prometheus, and a stray admin token.
# Refuses to touch any cluster that is not kind.
set -euo pipefail
cd "$(dirname "$0")/../.."
context=$(kubectl config current-context)
case "$context" in kind-*) ;; *) echo "refusing: $context is not a kind cluster" >&2; exit 1 ;; esac

kubectl apply -f deploy/kind/prometheus.yaml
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
url=$(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}')
cat > .local/cluster.env <<ENV
export PRODLEASH_KUBE_URL=$url
export PRODLEASH_KUBE_CA_FILE=$PWD/.local/ca.crt
export PRODLEASH_PROMETHEUS_URL=http://127.0.0.1:9090
ENV
# A stray credential with full rights in production, for the test that the lock stops it.
kubectl apply -f - <<YAML
apiVersion: v1
kind: ServiceAccount
metadata: {name: stray, namespace: default}
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata: {name: stray, namespace: shop-prod}
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: ClusterRole, name: admin}
subjects: [{kind: ServiceAccount, name: stray, namespace: default}]
YAML
kubectl create token stray -n default --duration=2h > .local/stray.token
