# 0006: A person by default

**Status:** accepted

## Context
Outside production, a change that the rules called harmless used to run with no person. Three rounds of unseen changes,
written to get around the rules, showed how much that relies on the rules being right: 38 of 124 severe changes would have
run alone. Every fix closed the gaps that were found, and the next round found others. None of the 38 was a change to live
production, because production always asks. See [results](../results.md).

## Decision
Every live change needs at least one approval, in every environment. Two things lift that:

- a target marked `unattended: true`, which production targets cannot be
- trust that an agent has [earned](../earned-autonomy.md) for exactly this kind of change, confirmed by a person

The executor checks this itself, from its own copy of the settings.

## Consequences
- A mistake in the rules no longer means that a severe change runs unseen. At worst one person is asked where two were due,
  or a person is asked about something that should have been blocked.
- More approvals in dev and staging. Teams that prefer speed there can choose it, for each target.
- The rules still matter: they decide what is blocked, who is asked, and what the approver reads.
