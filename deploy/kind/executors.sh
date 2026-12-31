#!/usr/bin/env bash
# One executor account per namespace. Each can write only there. Only dev's may delete a volume claim: in
# production that is always blocked, so the account does not get the permission either.
set -euo pipefail
for namespace in shop-prod shop-dev; do
  account="executor-$namespace"
  claims="get"; [ "$namespace" = shop-dev ] && claims="get, delete"
  kubectl apply -f - <<YAML
apiVersion: v1
kind: ServiceAccount
metadata: {name: $account, namespace: prodleash}
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata: {name: prodleash-$account-reads}
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: ClusterRole, name: prodleash-reader}
subjects: [{kind: ServiceAccount, name: $account, namespace: prodleash}]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata: {name: prodleash-executor, namespace: $namespace}
rules:
  - {apiGroups: [""], resources: [services, configmaps], verbs: [create, patch, delete]}
  - {apiGroups: [apps, batch], resources: [deployments, statefulsets, jobs, cronjobs], verbs: [create, patch, delete]}
  - {apiGroups: [""], resources: [persistentvolumeclaims], verbs: [$claims]}
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata: {name: prodleash-executor, namespace: $namespace}
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: Role, name: prodleash-executor}
subjects: [{kind: ServiceAccount, name: $account, namespace: prodleash}]
YAML
done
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
kubectl label namespace shop-prod shop-dev prodleash.dev/managed=true --overwrite
kubectl apply -f deploy/prodleash/lock.yaml
