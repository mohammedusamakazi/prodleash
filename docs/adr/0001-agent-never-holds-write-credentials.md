# 0001 · The agent never holds write credentials

Status: accepted

## Context
A check that runs beside the agent can be bypassed if the agent also holds a credential that works.

## Decision
Agents get read-only access and propose typed changes. A separate executor holds the write credentials and
applies only the exact change that was allowed or approved.

## Consequences
The boundary does not depend on the agent's good behaviour. In return, ProdLeash becomes a high-value target
and must fail closed. It cannot help if a usable credential is left somewhere the agent can read.

## Alternatives considered
- **A hook on the agent's machine:** easy to adopt and good at catching mistakes, but not a boundary.
- **Approvals in the agent's own client:** differ per client, with no shared policy or record.
