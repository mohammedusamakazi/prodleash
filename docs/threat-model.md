# Threat model

The last column says which phase of the [roadmap](../README.md#roadmap) an answer belongs to. Phases 1 to 3 are built for
Kubernetes, and for Terraform except undo and earned autonomy.

## What we protect
Production data, service availability, credentials, and a truthful record of what happened.

## Who we do not trust
| Party | Assumption |
|---|---|
| **The AI agent** | May be wrong, may be manipulated, and may argue convincingly. Never trusted |
| **What the agent reads** (logs, issues, code) | May contain hidden instructions |
| **The change itself** | Terraform code can run programs while it is being planned |
| **An approver** | Honest, but busy, and may approve without reading closely |

We do trust the people who run ProdLeash, the cluster it runs on, and its database host.

## Boundaries
```mermaid
flowchart LR
  classDef ext fill:#F6F5F1,stroke:#121A2B,color:#121A2B
  classDef core fill:#121A2B,stroke:#121A2B,color:#F6F5F1
  classDef key fill:#0E7C6B,stroke:#0E7C6B,color:#F6F5F1
  A["Agent<br/>untrusted, read-only"]:::ext -- "typed proposal" --> G["Gateway<br/>decides"]:::core
  G -- "approved change hash" --> E["Executor<br/>holds write credentials"]:::key
  G --> S["Plan sandbox<br/>can only read the cloud"]:::core
  P["Approver"]:::ext <-- "facts, decision" --> G
  E --> L["Live systems"]:::ext
```

## Threats
| # | Threat | Answer | Phase |
|---|---|---|---|
| T1 | The agent goes around the gateway | It holds no write credentials; an admission policy refuses writes from other identities in managed namespaces | 2 |
| T2 | The agent finds a stray credential | **Solved only where the lock applies.** In managed namespaces the lock refuses other service accounts. Elsewhere: secret scanning, narrow and short-lived credentials | 2 |
| T3 | Hidden instructions steer the agent | A fooled agent can still only propose; decisions use system facts, never the agent's reasoning | 1 |
| T4 | A harmful change looks harmless | Impact is worked out from the live system; anything unknown is treated more strictly | 1 (rules), 2 (live facts) |
| T5 | The agent claims the wrong environment | The environment comes from the registered target, the object must belong to it, and a change that reaches outside it is judged as production | 1, 2 |
| T6 | A change is altered after approval | The approval covers the hash of the change, the live version and the policy version | 2 |
| T7 | Terraform runs hostile code during planning | Only commits from the main branch. The code is [checked before it runs](terraform.md), then planned in a sandbox with read-only credentials and nothing else. **The network is only limited if you set it.** To apply, the same code runs with write credentials, after a person approved it | 2 |
| T8 | An approval is replayed or forged | Single use, expiring, tied to a known person who did not start the agent. With [company sign-in](company-sign-in.md), two approvals also mean two company accounts | 2 and 3 |
| T9 | The agent words the approval request to mislead | Code writes the facts; the agent's reason is shown apart and marked unverified | 2 |
| T10 | A harmful change is split into small ones | A person is asked after five changes an hour by one agent to one target. Changes are not yet assessed together | 2 |
| T11 | Secrets leak through plans or logs | Sensitive values removed before storage or display | 1 |
| T12 | History is rewritten | Hash-chained audit log. This **detects** edits; someone controlling the whole database could rebuild the chain, so its latest hash must also be kept elsewhere | 1 |
| T13 | The gateway fails or is overloaded | Fails closed: agents cannot write, people keep their normal route | 2 |
| T14 | The executor is compromised | Separate identity per environment, least privilege, short-lived credentials, no route in from agents | 2 |

## Accepted limits
- Impact analysis can miss a dependency it has no way to see. Known ones are listed under [blind spots](architecture.md#known-blind-spots).
- A person with production access can still cause harm directly. ProdLeash covers agents.
- An approver can approve a bad change. Verification and undo reduce the damage; they do not prevent it.
