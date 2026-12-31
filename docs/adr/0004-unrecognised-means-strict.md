# 0004 · Unrecognised means strict

Status: accepted

## Context
The first rules treated a setting they did not know as an ordinary edit. On the first round of unseen cases,
5 of 21 severe changes would have run with no person, and most misses came from that default.

## Decision
On resource types where mistakes are costly, a changed setting must be one the rules understand; otherwise the
change is I3. The same goes for unknown resource types, job steps and workflow edits. Rules are tested with
fresh rounds of cases, and the first score of each round is published.

## Consequences
In a second unseen round, 3 of 23 severe changes would have run with no person, and no safe change was stopped.
People will be asked about unfamiliar but harmless changes until rules exist for them.

Pull requests showed the same problem later. Patterns for known tricks missed 24 of 30 ways to weaken a check, and,
after more patterns, 15 of 22 new ones. So a change to an existing test, or to how checks are run, is now I3 unless it
is known to be harmless. A new test file is still allowed. Two labelled safe cases are asked about since then; their
labels stay as they were.
