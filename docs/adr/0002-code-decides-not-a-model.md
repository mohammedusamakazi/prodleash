# 0002 · Code decides, not a model

Status: accepted

## Context
A model could score the risk of a change, but its answer can vary, and text in the change can influence it.

## Decision
Allow, ask and block decisions come from code that uses facts about the change and the live system. The same
input gives the same answer, with reasons. If a fact is missing, the stricter class applies.

## Consequences
Decisions can be tested, repeated and explained. Unfamiliar kinds of change need new rules, and until then they
ask a person more often than strictly needed.
