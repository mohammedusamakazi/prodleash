#!/usr/bin/env bash
# The demo shop, with ProdLeash's accounts and policies from the Helm chart. The gateway and the executors then run
# outside the cluster, which is handy for development. To install all of ProdLeash instead, see docs/install.md.
set -euo pipefail
cd "$(dirname "$0")/../.."
deploy/kind/shop.sh
kubectl create namespace prodleash --dry-run=client -o yaml | kubectl apply -f -
helm template prodleash deploy/helm/prodleash -n prodleash -f config/targets.kind.yaml \
  -s templates/planner.yaml -s templates/executor-accounts.yaml -s templates/policies.yaml | kubectl apply -f -

umask 077
for account in planner executor-shop-prod executor-shop-dev; do
  kubectl create token "$account" -n prodleash --duration=2h > ".local/$account.token"
  { cat .local/cluster.env; echo "export PRODLEASH_KUBE_TOKEN_FILE=$PWD/.local/$account.token"; } > ".local/$account.env"
done
echo "ready: run 'kubectl port-forward -n monitoring service/prometheus 9090' and '. .local/planner.env'"
