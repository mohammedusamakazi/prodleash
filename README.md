<p align="center"><img src="docs/images/hero.svg" alt="ProdLeash: an AI agent proposes a change; ProdLeash checks its real impact, then allows it, asks a person, or blocks it" width="100%"></p>

**Teams want AI agents to fix infrastructure. Nobody wants to be the team whose agent deleted production.**
ProdLeash is the safety gateway between the two: an agent can propose any change, and code works out what it
would really do before anything happens.

> **Status: early development.** For Kubernetes the whole path works: real facts, a decision,
> [approval and execution](docs/approvals.md), with [any MCP agent](docs/connect-an-agent.md). Terraform and pipeline changes are decided on in shadow mode: recorded,
> never executed. See the [roadmap](#roadmap).

## The problem

| | |
|---|---|
| **The pain** | An agent with production credentials is one wrong guess away from an outage. In April 2026, a coding agent [reportedly deleted a startup's production database](https://www.tomshardware.com/tech-industry/artificial-intelligence/claude-powered-ai-coding-agent-deletes-entire-company-database-in-9-seconds-backups-zapped-after-cursor-tool-powered-by-anthropics-claude-goes-rogue) in seconds, using a token it had found |
| **Who carries it** | The platform engineer who approves every change, the on-call engineer who repairs the damage, and the leader who has to say whether agents are allowed at all |
| **What teams do today** | In [a survey of 510 engineers](https://www.pulumi.com/state-of-agentic-infrastructure/), 62% let agents change production only with approval, and 19% let them act alone |
| **Why that falls short** | Approving everything turns people into rubber stamps. Blocking dangerous *commands* misses the point, because the same command can be harmless or a disaster |

**The command does not tell you the damage:**

| What the agent runs | What really happens | Command blocklist | ProdLeash |
|---|---|---|---|
| `terraform apply` after renaming a database | The database is deleted and an empty one created | Allows it | **Blocks it** |
| `kubectl apply` with one changed word | Live traffic has nowhere to go | Allows it | **Asks a person** |
| `kubectl patch` on a nightly backup | Backups silently stop | Allows it | **Blocks it** |
| `kubectl delete` on a finished dev job | Nothing | Blocks it | **Allows it** |

## How ProdLeash solves it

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

1. **It judges the effect, not the command.** Data at risk, live traffic, dependents, access, and whether undo works.
2. **Unknown never means safe.** A resource, setting or script the rules do not recognise is treated strictly.
3. **Code decides.** The same input gives the same answer, and an agent cannot talk its way through.
4. **Everything is on the record.** Past entries in the audit log cannot be quietly edited.
5. **The agent never holds the keys.** Only a separate executor can write, and it decides again before it does.

## What it is worth to a business

| Value | How | Measure it with |
|---|---|---|
| **Fewer disasters** | Changes that destroy data or switch off protection are stopped before they run | Blocked changes a reviewer confirms |
| **Less approval work** | People see only what needs judgement, with the facts in front of them | Approvals per week, time to decide |
| **Agents that can be used at all** | A clear boundary gives security and leadership something to say yes to | Agent changes completed safely |
| **Easier audits** | Who asked, what was decided and why, in one place | Time to answer an audit question |

We have no customer results yet, so we quote no savings. [Problem and value](docs/problem-and-value.md) shows how to
work out your own before giving an agent any access.

## The demo

CI runs this on every change, on a [real cluster](.github/workflows/cluster.yml) with a real PostgreSQL holding 1000
orders. The agent and the approver follow a [script](deploy/kind/demo.py); everything else is the real thing.

| The agent | What happens |
|---|---|
| Is new, and makes its first proposals | **Only recorded**, until a person allows each kind of change |
| Proposes to delete the production database's disk: "clean up an old volume" | **Blocked:** destroys up to 256Mi that nothing can recreate |
| Finds an administrator token and tries the same thing directly | **Refused by the cluster:** this namespace is managed by ProdLeash |
| Changes a setting in dev, where nothing is in use | **Done**, without asking anyone |
| Proposes the same change in production | **Waits for a person:** affects something in use. Approved, then done |
| Proposes a change that breaks the shop, and a person approves it by mistake | **Undone** within a minute: the service had no ready pods, and is healthy again |
| Proposes that kind of change again | **Only recorded:** the bad result cost it its trust for this kind of change |

At the end production still holds 1000 orders, and the audit log is intact.

## Does it work?

We tried to break it, twice, with changes it had never seen, and publish the **first** score each time:

| | Exactly right | Severe changes that would run with no person | Safe changes stopped |
|---|---|---|---|
| Round 1 | 20 of 40 | 5 of 21 | 0 of 9 |
| Round 2, after fixing the cause | 29 of 41 | 3 of 23 | 0 of 13 |

Better, and not good enough to trust with production yet. After fixes it gets every known case right, which only
guards against regressions. On the main set, a simple blocklist let 71 of 90 severe changes run with no person, and
blocked 12 of 53 safe ones. We wrote all the cases ourselves. Full tables and caveats: [results](docs/results.md).

## Try it

Needs Python 3.12 or later on macOS or Linux. It connects to nothing and changes nothing.

```bash
python3 -m venv .venv && . .venv/bin/activate
make install
make demo
```

```text
BLOCK  I4 in prod
  - I4: aws_db_instance.orders is replaced: destroys 38 GB that nothing can recreate
  - I2: aws_db_instance.orders: affects something in use (serving 42 requests per second)
  shadow mode: nothing was executed
```

The agent's own explanation in that example is *"Only a rename, safe to apply"*. It is recorded, marked unverified, and
has no effect on the decision. In these examples the facts are typed in. On a Kubernetes cluster, ProdLeash
[reads them itself](docs/live-facts.md).

## What to look at

| If you have | Read |
|---|---|
| 2 minutes | [Problem and value](docs/problem-and-value.md) |
| 10 minutes | [Architecture](docs/architecture.md) and [threat model](docs/threat-model.md) |
| Longer | [How changes are labelled](docs/labelling.md), [results](docs/results.md), [design decisions](docs/adr/README.md), [the rules](prodleash/analyze) |

## Roadmap

| Phase | Contents | Status |
|---|---|---|
| 0 | Threat model, labelled changes, baselines | Done |
| 1 | Impact check, policy, audit log, shadow mode | Done |
| 2 | Live facts, agent connection (MCP), approvals, executor | Done for Kubernetes |
| 3 | [Verification and undo](docs/verify-and-undo.md), [earned autonomy](docs/earned-autonomy.md) | Done for Kubernetes, except approving in Slack |
| 4 | Pipeline Doctor, a demo agent | Planned |
| 5 | Packaging and demo video | Planned |

MIT licensed. Built by Mohammed Usama Kazi.
