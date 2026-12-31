# ProdLeash · AI agents propose. ProdLeash decides what's safe.

**Status: early development.** So far this repository has the threat model, a labelled set of infrastructure
changes, and results for three simple approaches. **The gateway itself is not built yet.**

ProdLeash is a safety gateway between AI agents and production. An agent can propose a Terraform, Kubernetes or
pipeline change, but it never holds the credentials to make it. ProdLeash works out what the change would really
affect, then allows it, asks a person, or blocks it.

```mermaid
flowchart LR
  classDef ext fill:#F6F5F1,stroke:#121A2B,color:#121A2B
  classDef core fill:#121A2B,stroke:#121A2B,color:#F6F5F1
  classDef key fill:#0E7C6B,stroke:#0E7C6B,color:#F6F5F1
  A["AI agent<br/>read-only"]:::ext -- "proposes" --> I["Impact check<br/>who is affected?"]:::key
  I --> P["Policy<br/>code, not a model"]:::key
  P -- "no live effect" --> E["Executor<br/>holds the credentials"]:::core
  P -- "risky" --> H["A person approves<br/>this exact change"]:::ext
  P -- "destroys data" --> B["Blocked,<br/>with the reason"]:::ext
  H --> E --> L["Live systems"]:::ext
```

## Why a command blocklist is not enough
The same command can be harmless or a disaster. What matters is what it touches.

| Change | Command | Real effect |
|---|---|---|
| Rename a database in Terraform | `terraform apply` | Deletes the database and creates an empty one |
| Edit one word in a Service | `kubectl apply` | Live traffic has nowhere to go |
| Delete a finished Job | `kubectl delete` | Nothing |

On our labelled set, a simple blocklist let **71 of 90** severe changes run with no person involved, and blocked
12 of 53 safe ones. We wrote both the set and the blocklist, so read these as kinds of mistake, not real-world
rates. Full tables and caveats: [docs/results.md](docs/results.md).

## Run the checks
Needs Python 3.12 or later. Nothing here connects to a cluster or a cloud account.

```bash
python3 -m venv .venv && . .venv/bin/activate
make install
make test
make evals
```

## What to look at
- [docs/labelling.md](docs/labelling.md): how a change gets its impact class, and the limits of the set
- [evals/cases/](evals/cases): the labelled changes
- [docs/threat-model.md](docs/threat-model.md): what could go wrong, and which phase answers it
- [docs/adr/](docs/adr/README.md): design decisions

## Roadmap
| Phase | Contents | Status |
|---|---|---|
| 0 | Threat model, labelled changes, baselines | Done |
| 1 | Impact check, policy, audit log | Next |
| 2 | Agent connection (MCP), approvals, executor | Planned |
| 3 | Verification, undo, earned autonomy | Planned |
| 4 | Pipeline Doctor, a demo agent | Planned |
| 5 | Packaging and demo video | Planned |

MIT licensed. Built by Mohammed Usama Kazi.
