# Approvals and execution

```mermaid
sequenceDiagram
  participant A as Agent
  participant G as Gateway
  participant P as Approver
  participant E as Executor
  participant K as Cluster
  A->>G: Proposal
  G->>K: Read facts, dry run
  G-->>A: Needs approval
  P->>G: Approve this exact change
  E->>G: Take the next ready change
  E->>K: Read facts and decide again
  alt stricter than before, or the object changed
    E->>G: Void, propose again
  else unchanged
    E->>K: Write, only if still this version
    E->>K: Watch health, undo if worse
    E->>G: Verified, undone or escalated
  end
```

## What an approval covers
One **seal**: a hash of the proposal, its result, the live object, the decision and the rules version. If any of them
changes, the approval is void. An approval also:

- expires after 30 minutes and is used once
- counts once per person, so two approvals means two people
- cannot come from the person who runs the agent

## Why the executor decides again
Time passes between a decision and its execution, and the gateway is the part that talks to agents. So the executor
reads the facts and applies the rules itself. **A blocked change stays blocked even if someone edits the database to say it was
approved.** The final write names the exact version that was checked, and the cluster refuses it if that has moved on.

If the cluster gives no clear answer, the change is marked `unclear` and left to a person. It is never tried twice.

## The lock
The namespaces of every registered target refuse writes from all service accounts except that target's executor and
Kubernetes itself ([policies.yaml](../deploy/helm/prodleash/templates/policies.yaml)). They are matched by name, so
changing a label does not unlock them. CI gives a stray account full admin rights in
production and checks that it still cannot delete the database's disk.

## Limits
- The gateway can record approvals, so whoever takes it over can approve what an approver could. They still cannot run a
  blocked change.
- The lock covers service accounts. People keep their normal access, which is also the way in if ProdLeash is down.
- More than five changes an hour by one agent to one target need a person. There is no deeper analysis yet of whether
  several small changes add up to a large one.

## Run it
To install it in a cluster, see [install.md](install.md). For development, each part is one command, configured by
environment variables. `deploy/kind/up.sh` writes the cluster settings for both.

```bash
export PRODLEASH_DATABASE_URL=postgresql://...
export PRODLEASH_SESSION_SECRET=$(openssl rand -hex 32)
cp config/access.example.yaml config/access.yaml        # then add your own agents and people

( . .local/planner.env && python -m prodleash serve --local --targets config/targets.kind.yaml ) &
( . .local/executor-shop-prod.env && python -m prodleash execute --target shop-prod --targets config/targets.kind.yaml ) &
```
The approvals page is then at http://127.0.0.1:8080. `python -m prodleash verify --database` checks the audit log.
