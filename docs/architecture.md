# Architecture

Everything shown here is in this repository and tested. What is still missing is in the [roadmap](../README.md#roadmap).

## The whole system
```mermaid
flowchart LR
  classDef ext fill:#F6F5F1,stroke:#121A2B,color:#121A2B
  classDef built fill:#0E7C6B,stroke:#0E7C6B,color:#F6F5F1
  AG["AI agent<br/>read-only access"]:::ext
  PPL["Approvers"]:::ext
  LIVE["Live systems<br/>Kubernetes · Terraform · GitHub"]:::ext
  subgraph PL["ProdLeash"]
    MCP["Agent connection<br/>MCP, typed proposals"]:::built
    COL["Dry run and live facts<br/>Kubernetes and Terraform"]:::built
    IMP["Impact check"]:::built
    POL["Policy"]:::built
    AUD[("Audit log<br/>hash chain")]:::built
    APR["Approvals"]:::built
    EXE["Executor<br/>only holder of write access"]:::built
    VER["Verify, undo,<br/>earned autonomy"]:::built
  end
  AG --> MCP --> COL --> IMP --> POL
  POL -- "ask" --> APR --> EXE
  APR <--> PPL
  POL -- "allow" --> EXE --> LIVE
  POL --> AUD
  EXE --> VER
  COL -. "read" .-> LIVE
  style PL fill:#FFFFFF,stroke:#0E7C6B,color:#121A2B
```
## The two ways to run it
- **Shadow mode on the command line:** you give it a change, it decides and records. Nothing is executed. This is the only
  way for pipelines so far.
- **The gateway, for Kubernetes and [Terraform](terraform.md):** agents propose over MCP, and approved changes are carried out. The steps are in
  [approvals.md](approvals.md), and the installation in [install.md](install.md).

## How the impact is worked out
Every rule that matches adds a finding. **The most severe one decides**, so a dangerous line cannot hide among harmless ones.

```mermaid
flowchart TB
  classDef q fill:#F6F5F1,stroke:#121A2B,color:#121A2B
  classDef stop fill:#121A2B,stroke:#121A2B,color:#F6F5F1
  classDef ok fill:#0E7C6B,stroke:#0E7C6B,color:#F6F5F1
  Q1["Destroys data, or turns off a safety control?"]:::q -- yes --> I4["I4 · blocked in production"]:::stop
  Q1 -- no --> Q2["Hard to undo, wider access, or not recognised?"]:::q
  Q2 -- yes --> I3["I3 · two approvals"]:::stop
  Q2 -- no --> Q3["Affects something in use?"]:::q
  Q3 -- yes --> I2["I2 · one approval"]:::stop
  Q3 -- no --> Q4["Changes anything live?"]:::q
  Q4 -- yes --> I1["I1 · one approval, or earned trust"]:::q
  Q4 -- no --> I0["I0 · allowed"]:::ok
```
Outcomes shown are for production. Other environments are in [labelling.md](labelling.md). There too, every live change
needs a person unless the target is marked `unattended` ([why](adr/0006-a-person-by-default.md)).

## Components
| Component | Job | Code | Status |
|---|---|---|---|
| Change and fact schemas | Accept only known shapes; identify a change by its hash | `prodleash/change.py` | Built |
| Impact check | Rules for Terraform (AWS types), Kubernetes and pipelines | `prodleash/analyze/` | Built |
| Policy | Impact class and environment to outcome, with limits fixed in code | `prodleash/policy.py`, `impact.py` | Built |
| Targets | The real environment of each target | `prodleash/targets.py` | Built |
| Audit log | Hash-chained record, in PostgreSQL for the gateway and in a file for the command line | `prodleash/audit.py` | Built |
| Secret removal | Cleans text before it is stored or shown | `prodleash/redact.py` | Built |
| Live facts | Exact result, traffic, dependents and stored data, read from a cluster ([more](live-facts.md)) | `prodleash/live/` | Built for Kubernetes |
| Gateway | Takes proposals over HTTP, decides, stores, collects approvals ([more](approvals.md)) | `prodleash/gateway/` | Built |
| Terraform planner and sandbox | Checks a commit, and plans it where it finds nothing to steal ([more](terraform.md)) | `prodleash/terraform/` | Built for AWS |
| Executor | One per target. Decides again, then writes exactly what was approved | `prodleash/executor.py`, `prodleash/terraform/executor.py` | Built for Kubernetes and Terraform |
| Agent connection | Three MCP tools: propose for Kubernetes or Terraform, and look up ([more](connect-an-agent.md)) | `prodleash/mcp_server.py` | Built |
| Verify and undo | Watches health after a change, and takes it back if something got worse ([more](verify-and-undo.md)) | `prodleash/live/health.py`, `prodleash/undo.py` | Built for Kubernetes |
| Earned autonomy | A record per agent version, kind of change and environment, and the stop switch ([more](earned-autonomy.md)) | `prodleash/autonomy.py`, `prodleash/gateway/trust.py` | Built |

## Choices that shape it
| Choice | Reason | Cost |
|---|---|---|
| Code decides, not a model | Repeatable, testable, cannot be persuaded | New kinds of change need new rules |
| Unrecognised means strict | Round 1 showed the opposite default was dangerous | More questions for people at first |
| Limits in code, not configuration | A settings file cannot switch off the worst-case block | Changing them needs a release |
| Few dependencies | Less to trust in a security tool | Some things are written by hand |

More in the [design decisions](adr/README.md).

## Known blind spots
A review before the first merge tried 45 inputs that no test covered. 33 did not get the answer they should have,
although every check was green. Reviews since then found more, for example a disk that is deleted by giving it a new
owner. All are fixed and kept as tests, many in `tests/test_hostile_input.py`. Expect more like them.

- Pipeline facts are still typed in by hand, so those decisions are only as good as their input.
- For Terraform, use is not measured, so everything counts as in use. Only the connections of a database are shown.
- Facts describe a whole Terraform plan, not each resource in it.
- Terraform rules cover common AWS types. Other clouds fall back to "not recognised", which is strict.
- A changed setting or field needs a rule that knows it is harmless. Such a rule can be wrong: a name like `CACHE_TTL` says
  nothing about what a program does with it.
- A new object is checked less closely than a change to an existing one, because nothing depends on it yet.
- Application code in a pull request is only searched for a few known security mistakes.
- Pull requests are read line by line, so a check weakened in an unusual way can be missed. Code that behaves
  differently while it is being tested is one example. A person still has to merge the pull request.
