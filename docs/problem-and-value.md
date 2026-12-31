# Problem and value

## The story
An agent is asked to tidy up some Terraform. It renames a database from `orders` to `orders-main`. The code looks
better, the tests pass, and its message says "only a rename".

Terraform cannot rename that database in this case. The plan is to **delete it and create an empty one**.

A person approving their thirtieth change of the day may well miss that line. A tool that blocks the word "delete"
sees only `terraform apply`. ProdLeash reads the plan, sees 38 GB of orders that nothing can recreate, and blocks it.

## Who feels it
| Person | Today | With ProdLeash |
|---|---|---|
| **Platform engineer** | Reads every agent change, safe or not | Sees only changes that need judgement, with the facts |
| **On-call engineer** | Finds out when the alarm rings | The worst changes are stopped before they run |
| **Security** | Has to trust a prompt that says "be careful" | Has a boundary enforced by code, and a record |
| **Engineering leader** | Chooses between banning agents and hoping | Can start in shadow mode and widen access on evidence |

## Why the usual answers fall short
| Approach | Where it breaks |
|---|---|
| **Approve everything** | Safe work waits, and people stop reading |
| **Block dangerous commands** | Misses harmful edits, and blocks harmless clean-ups |
| **Tell the agent to be careful** | Hidden text in a log can tell it something else |
| **Ask another model to judge the risk** | It can be persuaded too, and may answer differently tomorrow |
| **Keep agents out of production** | Safe, and gives up the benefit |

## The value
1. **Risk:** the few changes that can end a business day, or a business, are stopped.
2. **Time:** reviewers spend attention where it matters.
3. **Speed:** safe work does not wait for a person.
4. **Confidence:** a reason and a record for every decision.

## Work out your own numbers
There are no customer results yet, so there is no savings claim here. Shadow mode is designed to give you the inputs,
because it records what *would* have happened while nothing changes.

| Question | Calculation |
|---|---|
| Review time saved per month | (changes reviewed now − changes ProdLeash would still send to a person) × minutes per review |
| Loss avoided per year | severe changes stopped × share that would really have gone through × cost of one incident |
| Price of being too strict | safe changes stopped × delay for each one |

Count the third line as honestly as the first two. If it is larger, ProdLeash is not worth it for you yet.

## What it does not do
- It does not find or remove credentials an agent can pick up elsewhere.
- It does not cover direct cloud API calls, database queries or shell access.
- It does not replace backups, tests or code review.
- It covers AI agents, not people with production access.
