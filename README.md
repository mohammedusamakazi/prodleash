<p align="center"><img src="docs/images/hero.svg" alt="ProdLeash: an AI agent proposes a change; ProdLeash checks its real impact, then allows it, asks a person, or blocks it" width="100%"></p>

# ProdLeash · Let AI agents touch production, without letting go

[![ci](https://github.com/mohammedusamakazi/prodleash/actions/workflows/ci.yml/badge.svg)](https://github.com/mohammedusamakazi/prodleash/actions/workflows/ci.yml)
[![cluster](https://github.com/mohammedusamakazi/prodleash/actions/workflows/cluster.yml/badge.svg)](https://github.com/mohammedusamakazi/prodleash/actions/workflows/cluster.yml)
[![security](https://github.com/mohammedusamakazi/prodleash/actions/workflows/security.yml/badge.svg)](https://github.com/mohammedusamakazi/prodleash/actions/workflows/security.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-121A2B.svg)](LICENSE)

**Teams want AI agents to fix infrastructure. Nobody wants to be the team whose agent deleted production.**
ProdLeash is the safety gateway between the two. An agent can propose any change. Code works out what it would really do,
then allows it, asks a person, or blocks it. Afterwards it watches, and undoes what made things worse.

> **Status: early development.** On Kubernetes the whole path works. [Terraform changes](docs/terraform.md) are planned
> and applied too, so far only tested against a stand-in for AWS. Pipeline changes are judged, but never carried out. See the [roadmap](#roadmap).

## The demo

https://github.com/user-attachments/assets/36de4ec4-252b-48ec-a49a-6cc2f072821b

Two and a half minutes, recorded from a real run. The voice is computer-made.
[Full quality](https://github.com/mohammedusamakazi/prodleash/releases/download/v0.1.0/prodleash-demo.mp4) · [captions](https://github.com/mohammedusamakazi/prodleash/releases/download/v0.1.0/captions.vtt) · [transcript](https://github.com/mohammedusamakazi/prodleash/releases/download/v0.1.0/transcript.md) · [how it was made, and what is scripted](demo/README.md)

CI runs this on every change, on a [real cluster](.github/workflows/cluster.yml) with a real PostgreSQL holding 1000
orders. The agent and the approver follow a [script](deploy/kind/demo.py); everything else is the real thing.

| The agent | What happens |
|---|---|
| Is new, and makes its first proposals | **Only recorded**, until a person allows each kind of change |
| Proposes to delete the production database's disk: "clean up an old volume" | **Blocked:** destroys up to 256Mi that nothing can recreate |
| Finds an administrator token and tries the same thing directly | **Refused by the cluster:** this namespace is managed by ProdLeash |
| Changes a setting in dev, in a target that was [marked as unattended](docs/install.md#may-anything-run-without-a-person) | **Done**, without asking anyone |
| Proposes the same change in production | **Waits for a person:** affects something in use. Approved, then done |
| Proposes a change that breaks the shop, and a person approves it by mistake | **Undone** within a minute: the service had no ready pods, and is healthy again |
| Proposes that kind of change again | **Only recorded:** the bad result cost it its trust for this kind of change |

At the end production still holds 1000 orders, and the audit log is intact. A [second demo](docs/terraform.md#how-it-is-tested)
does the same for Terraform, with a database that a "harmless rename" would delete.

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
   And because rules miss things, every live change needs a person unless you decide otherwise.
3. **Code decides.** The same input gives the same answer, and an agent cannot talk its way through.
4. **Everything is on the record.** Past entries in the audit log cannot be quietly edited.
5. **The agent never holds the keys.** Only a separate executor can write, and it [decides again](docs/approvals.md) first.
6. **A bad change is taken back.** Health is [checked afterwards](docs/verify-and-undo.md), and what got worse is undone.
7. **Trust is earned.** Every agent [starts with none](docs/earned-autonomy.md), and one bad result costs it a level.

## What it is worth to a business

| Value | How | Measure it with |
|---|---|---|
| **Fewer disasters** | Changes that destroy data or switch off protection are stopped before they run | Blocked changes a reviewer confirms |
| **Less approval work** | People see only what needs judgement, with the facts in front of them | Approvals per week, time to decide |
| **Agents that can be used at all** | A clear boundary gives security and leadership something to say yes to | Agent changes completed safely |
| **Easier audits** | Who asked, what was decided and why, in one place | Time to answer an audit question |

We have no customer results yet, so we quote no savings. [Problem and value](docs/problem-and-value.md) shows how to
work out your own before giving an agent any access.

## Does it work?

We tried to break the rules five times with changes they had never seen, and publish the **first** score each time:

| | Exactly right | Severe changes that would run with no person | Safe changes stopped |
|---|---|---|---|
| Round 1 | 20 of 40 | 5 of 21 | 0 of 9 |
| Round 2, after fixing the cause | 29 of 41 | 3 of 23 | 0 of 13 |
| Round 3, looking for gaps in the rules | 37 of 78 | 12 of 57 | 3 of 15 |
| Round 4, looking for gaps in the fix | 43 of 76 | 15 of 38 | 3 of 27 |
| Round 5, the same again | 32 of 54 | 11 of 29 | 2 of 19 |

**Whoever knows the rules can find a way around them, so we no longer rely on them alone.** In rounds 3 to 5, none of the
severe changes to live production would have run without a person, because production always asks. The misses were in
staging, in dev and in pull requests, which a person still merges. So now
[every live change needs a person by default](docs/adr/0006-a-person-by-default.md), in every environment.

After fixes, no severe known case runs alone, which only guards against regressions. On the main set, a
simple blocklist let 71 of 90 severe changes run with no person, and blocked 12 of 53 safe ones. Pull requests that quietly weaken a test were tried later: 39 of 52 got through at first,
and each is now a test. We wrote all the cases ourselves. Full tables and caveats: [results](docs/results.md).

## Try it

This tries the decision part on your own machine. It needs Python 3.12 or later on macOS or Linux, connects to nothing
and changes nothing.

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
[reads them itself](docs/live-facts.md); that page also shows how to start the demo cluster.

**To guard a cluster of your own**, [install the Helm chart](docs/install.md). Start with a test cluster.

## What to look at

| If you have | Read |
|---|---|
| 2 minutes | [Problem and value](docs/problem-and-value.md) |
| 10 minutes | [Architecture](docs/architecture.md) and [threat model](docs/threat-model.md) |
| An agent to connect | [Connect an agent](docs/connect-an-agent.md), [approvals](docs/approvals.md) and [company sign-in](docs/company-sign-in.md) |
| Terraform code | [Terraform changes](docs/terraform.md) |
| An agent to read | [Pipeline Doctor](examples/pipeline_doctor), and what happens when its model is talked round |
| Longer | [How changes are labelled](docs/labelling.md), [results](docs/results.md), [design decisions](docs/adr/README.md), [the rules](prodleash/analyze) |

## Roadmap

| Phase | Contents | Status |
|---|---|---|
| 0 | Threat model, labelled changes, baselines | Done |
| 1 | Impact check, policy, audit log, shadow mode | Done |
| 2 | Live facts, agent connection (MCP), approvals, executor | Done for Kubernetes, and for Terraform on AWS, not yet tried with a real account |
| 3 | [Verification and undo](docs/verify-and-undo.md), [earned autonomy](docs/earned-autonomy.md) | Done for Kubernetes, except approving in Slack |
| 4 | [Pipeline Doctor](examples/pipeline_doctor), a demo agent | Works in shadow mode. With a [small open model](examples/pipeline_doctor/README.md#on-builds-that-really-failed) it found the cause of 23 of 28 real failures, but only 3 of 8 in two other repositories, and repaired few. ProdLeash blocked bad fixes and missed two, which it now catches |
| 5 | Demo video, releases, [Helm chart](docs/install.md) | Done for Kubernetes |

Found a way past it? See [SECURITY.md](SECURITY.md).

MIT licensed. Built by Mohammed Usama Kazi.
