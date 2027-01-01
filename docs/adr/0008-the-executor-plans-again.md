# 0008: The executor makes its own Terraform plan

**Status:** accepted

## Context
Terraform can save a plan and apply it later. That file holds secrets in clear text, and it would have to travel from the
part that plans to the part that applies. Whoever could change it on the way would decide what is applied.

## Decision
The plan that people approve is never applied. After the approval, the executor fetches the commit, checks the code and plans
again with its own credentials. The approval covers a hash of every planned change, except one clock that AWS reports for
databases and that moves by itself. If the new plan has another hash, the
approval is void. If it is the same, the executor applies its own plan at once, and Terraform refuses it if the state has
changed since.

A person has to approve every Terraform change, in every environment. There is no undo: applying the previous commit does not
bring data back and can destroy more. What is left half-way goes to a person.

## Consequences
- A planner that was taken over can show an approver something false, but the executor compares that as well, and stops.
- Every change is planned twice, which takes minutes for a large folder.
- Someone who changes the cloud between approval and execution makes the approval void. That is intended.
- Code whose plan is different every time, for example with `plantimestamp()`, can never be applied.
