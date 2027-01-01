# Live facts

An agent says what it wants to change. It cannot say what the change affects: ProdLeash reads that itself.

```mermaid
flowchart LR
  classDef ext fill:#F6F5F1,stroke:#121A2B,color:#121A2B
  classDef built fill:#0E7C6B,stroke:#0E7C6B,color:#F6F5F1
  A["Proposal<br/>object and patch"]:::ext --> T["Does the object belong<br/>to this target?"]:::built
  T --> D["Dry run<br/>the exact result"]:::built
  D --> G["Dependency search<br/>who may notice?"]:::built
  G --> R["Request rate<br/>is it in use?"]:::built
  R --> P["Decision"]:::built
```

| Fact | Where it comes from | If it cannot be read |
|---|---|---|
| Exact result | Server-side dry run | Treated as I3 or higher |
| Dependents | Selectors, volumes, ConfigMaps, routes, and service names in settings | Treated as I3 or higher |
| Traffic | Prometheus, for the services involved | Assumed to be in use |
| Stored data | Volume claims. A claim that has a disk counts as holding data, since its contents cannot be seen | Assumed to hold data |
| Environment | The registered target, checked against the object's namespace | Refused |

## A label is not a boundary
A job in dev can still delete the production database, if that is the address it was given. So ProdLeash also looks at
where a change points, and at who uses what it changes. If either is outside the registered target, the change is judged
as production.

## A preview needs write permission
Kubernetes checks a dry run with the same permissions as a real write, so a read-only account cannot preview a change.
The planner therefore has write permission **and** an admission policy that refuses anything from it that is not a dry
run ([policies.yaml](../deploy/helm/prodleash/templates/policies.yaml)). CI tries a real write with the planner's own token and expects
it to be refused.

## Limits
- Secrets are refused completely. The planner cannot read them, and an agent should not be sending them.
- Terraform and pipeline facts are still typed in.
- Dependencies are found by service name. One that is written as an IP address, kept in a Secret, or exists only inside a
  program or outside the cluster cannot be seen.
- A database has no request count of its own. It is judged by the services that use it.
- Data that can be recreated is listed in the target file, not on the object, so an agent cannot mark it as disposable.

## Try it
On a kind cluster (the script refuses any other kind of cluster). It needs Helm as well:

```bash
kind create cluster
deploy/kind/up.sh
kubectl port-forward -n monitoring service/prometheus 9090 &
. .local/planner.env
python -m prodleash plan examples/live/delete-database-disk.json --targets config/targets.kind.yaml
```
