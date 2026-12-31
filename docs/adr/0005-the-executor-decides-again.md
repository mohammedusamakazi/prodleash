# 0005: The executor decides again

**Status:** accepted

## Context
Minutes can pass between a decision and its execution, and the live system moves. The gateway also talks to agents, so it is
the part most likely to be attacked.

## Decision
The executor does not simply run what is marked as approved. It reads the facts, applies the same rules, and stops if the
answer is stricter, the object has changed, or there are too few approvals. The write names the exact version it checked.

## Consequences
- A forged or stale approval cannot run a blocked change.
- Every change is planned twice, which costs a few seconds.
- The executor needs read access as wide as the planner's.
- In a busy system some approvals become void and have to be asked for again. That is the intended direction to fail in.
