# Install ProdLeash in a cluster

**This is early software. Start with a test cluster.** You need Kubernetes 1.30 or later, Helm 3.8 or later (CI uses 4.3),
a PostgreSQL database, and cluster administrator rights for the installation.

```mermaid
flowchart LR
  classDef ext fill:#F6F5F1,stroke:#121A2B,color:#121A2B
  classDef built fill:#0E7C6B,stroke:#0E7C6B,color:#F6F5F1
  A["AI agent"]:::ext --> G["Gateway<br/>can read, and preview"]:::built
  P["Approvers"]:::ext --> G
  G --> D[("PostgreSQL<br/>yours")]:::ext
  D --> E1["Executor for shop-prod<br/>can write only there"]:::built
  D --> E2["Executor for shop-dev<br/>can write only there"]:::built
  E1 --> N1["shop-prod, locked"]:::ext
  E2 --> N2["shop-dev, locked"]:::ext
```

## Before you install: what the lock stops
From the moment of installation, **no service account can write to the namespaces you list**, except that target's
executor and Kubernetes itself. That also stops a deployment pipeline, Argo CD or an operator that writes there with a
service account of its own. People who sign in as themselves are not affected. So begin with a namespace that nothing
else deploys to.

## Steps
**1. List what agents may propose changes to**, in `values.yaml`. The namespaces must exist.

```yaml
targets:
  shop-prod:
    environment: prod
    namespaces: [shop-prod]
  shop-dev:
    environment: dev
    namespaces: [shop-dev]
prometheus:
  url: http://prometheus.monitoring:9090 # without it, everything counts as in use
```

**2. Say who may propose and who may approve**, in `access.yaml`. Start from the
[example](../config/access.example.yaml), which also says how to make an agent's token. People can use their
[company account](company-sign-in.md) instead of a password. To hash a person's password:

```bash
docker run --rm -it ghcr.io/mohammedusamakazi/prodleash:0.4.0 hash-password
```

**3. Store the secrets.** The chart only refers to this Secret. Helm keeps a copy of everything it is given, so they should
not be passed to it.

```bash
kubectl create namespace prodleash
kubectl create secret generic prodleash -n prodleash \
  --from-file=access.yaml \
  --from-literal=database-url='postgresql://USER:PASSWORD@HOST:5432/DATABASE' \
  --from-literal=session-secret="$(openssl rand -hex 32)"
```

**4. Install.**

```bash
helm install prodleash oci://ghcr.io/mohammedusamakazi/charts/prodleash --version 0.4.0 \
  -n prodleash -f values.yaml --wait
```

**5. Open the approvals page**, and [connect an agent](connect-an-agent.md).

```bash
kubectl port-forward -n prodleash service/prodleash 8080:80    # then http://localhost:8080
```

Sign-in needs HTTPS. Most browsers make an exception for `localhost`, but Safari does not. For daily use, set up the
`ingress` with a certificate. Every setting is in [values.yaml](../deploy/helm/prodleash/values.yaml).

## May anything run without a person?
Not at first. Every live change needs an approval, in dev too. To let changes that the rules call harmless run alone,
mark a target outside production:

```yaml
  shop-dev:
    environment: dev
    namespaces: [shop-dev]
    unattended: true
```

**The rules [miss things](results.md)**, so do this only where a mistake is cheap.

Up to v0.2.0 there is no such setting, and harmless changes outside production always run alone.

## Later
| Task | How |
|---|---|
| Add a person or an agent | Update the Secret, then `kubectl rollout restart -n prodleash deployment/prodleash-gateway` |
| Add a target | Change `values.yaml`, then `helm upgrade` |
| Check the audit log | `kubectl exec -n prodleash deployment/prodleash-gateway -- python -m prodleash verify --database` |
| Upgrade | `helm upgrade`. An executor first finishes the change it is carrying out |
| Remove it | `helm uninstall prodleash -n prodleash`. **This also takes the lock off** |

## Limits
- Install it once per cluster. It guards the cluster it runs in.
- A target consists of namespaces or of [Terraform code](terraform.md). Changes to objects outside any namespace are refused.
- Whoever can change the `prodleash` namespace can change who approves. Keep agents and their tokens out of it.
- The gateway runs as one copy. While it restarts, agents cannot propose anything, and the lock stays on.

CI [installs the chart](../.github/workflows/install.yml) on a new cluster for every change, plays the whole demo against
it, upgrades it and removes it again.
