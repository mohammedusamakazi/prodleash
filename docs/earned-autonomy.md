# Earned autonomy

Trust is not a setting for a whole agent. It belongs to **one version of one agent, for one kind of change, in one
environment**: for example, patching a Deployment in dev.

| Level | What happens |
|---|---|
| **Shadow** | Every agent starts here. Decisions are recorded and nothing runs |
| **Supervised** | Every live change needs approval. On a target marked `unattended`, low impact runs without it |
| **Alone** | Changes that normally need one approval may run without it, below the ceiling |

## Up slowly, down at once
- A person confirms every step up, and it cannot be the person who runs the agent.
- Working alone takes **100 verified changes** since the last step, with no bad result.
- One bad result (undone, escalated, or marked as wrong by a person) takes it down a step immediately, and the count
  starts again.
- A new model, prompt or tool version starts in shadow mode again.

## The ceiling
However good the record, a person is always needed for a production change that affects something in use, for anything
hard to undo, and for anything that widens access. Destroying production data stays blocked. This is in code, not in settings.

## What 100 good changes prove
Less than it seems. The table shows how often an agent with a given true failure rate gets through its first 100 changes
without a bad result, and how many changes it then makes alone, on average, before the first bad one:

| True failure rate | Passes its first 100 | Changes until a bad one |
|---|---|---|
| 0.1% | 90.5% | 1000 |
| 1% | 36.6% | 100 |
| 3% | 4.8% | 33 |
| 5% | 0.6% | 20 |
| 10% | 0.0% | 10 |

So 100 good changes mean the failure rate is probably below 3%. They do not mean zero. That is why the ceiling exists,
and why losing trust is automatic. An agent that keeps trying gets more than one chance to pass, which is one reason a person
decides.

## Building a record by cheating
Changes without an effect do not count, and neither do results that were not verified. One object counts at most 10 times,
so a record needs at least 10 different objects. An agent could still collect easy changes of the same kind; the
person confirming should look at what they were.

## Stop everything
The button on the first page stops all agents at once: nothing new is accepted and nothing waiting is started. A change
already in progress is still watched, and undone if needed.
