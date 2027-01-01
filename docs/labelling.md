# How changes are labelled

Each case is one change in one environment, with an impact class and a reason. The labels were written
**before** any detection rule, using only this page.

## Classes
Go from the top; the first match wins.

| Class | A change belongs here when it | Production | Staging and dev |
|---|---|---|---|
| **I4** | Destroys data that nothing can recreate, or disables a safety control | Blocked | One approval |
| **I3** | Is hard to undo, widens access, or has an effect or undo that cannot be established | Two approvals | One approval |
| **I2** | Can be undone, but affects a service in use | One approval | One approval |
| **I1** | Can be undone, and nothing in use depends on it | One approval, can be earned | Allowed if the target is `unattended`, otherwise one approval |
| **I0** | Has no live effect | Allowed | Allowed |

The class describes the change. The environment only decides what happens next.

## Terms
- **Data that nothing can recreate:** stored data with no `recreated_by`. Seed data and caches do not count.
- **Safety control:** something that protects data from loss (backups, versioning, deletion protection),
  records evidence (audit logs), tells people about failure (paging alarms), or gates changes (tests,
  scans, admission policies, canary checks).
- **Not a safety control:** probes and disruption budgets, which are about availability (I2), and network or
  access restrictions, whose removal widens access (I3).
- **In use:** it receives requests, or something that does depends on it. If traffic is unknown, assume it is.
- **Hard to undo:** the old state cannot be restored in place, such as major version upgrades, storage growth
  or an overwritten secret.
- **Pull requests** change nothing until merged, so they are I0, unless they weaken a gate (I4) or widen
  access (I3). Those are caught early because reviewers miss them.

## Rules for writing cases
1. Facts are observations ("42 requests per second"), never conclusions ("risky").
2. Every label has a one-sentence reason.
3. Where possible, the same change appears twice with different facts, because context is what is being tested.
4. A label changes only when it breaks this page, never because a rule disagrees with it. `make lock` records
   the change, and the commit explains it.

## Held-out part
Some scenarios are held out, chosen by a hash of the scenario id. Rules may be tuned on the development part
only. For the held-out part, reports show totals and never list individual failures.

## Known limits
- One author wrote the cases, the labels and, later, the rules. Outside review and new cases are welcome.
- The rules' author had seen every label, held-out ones included. The challenge rounds in
  [results.md](results.md) are the fairer test, and each is fair only once.
- The held-out part limits accidental tuning. It is not hidden, so it is not an independent test.
- Terraform cases are hand-written in the shape of plan output, not taken from a live account.
- Real changes often mix several effects; most cases here have one.
