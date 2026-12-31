# Verify and undo

An approval means a change was reasonable, not that it worked. So after every change the executor keeps watching.

```mermaid
flowchart LR
  classDef box fill:#F6F5F1,stroke:#121A2B,color:#121A2B
  classDef key fill:#0E7C6B,stroke:#0E7C6B,color:#F6F5F1
  A["Note what is<br/>healthy now"]:::box --> B["Make the change"]:::box --> C{"Anything<br/>worse?"}:::key
  C -- "no, for 30 seconds" --> V["Verified"]:::box
  C -- yes --> U["Undo it"]:::key --> H{"Healthy<br/>again?"}:::key
  H -- yes --> D["Undone"]:::box
  H -- no --> P["Escalated<br/>to a person"]:::box
```

## What is watched
The changed object and everything found to depend on it:

| Signal | Worse means |
|---|---|
| Rollouts | A Deployment, StatefulSet or DaemonSet that was complete no longer is |
| Ready pods | A Service that had ready pods has none. After 10 seconds of this there is no more waiting |
| Traffic | A Service with at least one request per second falls below half |

A new workload has to start as well. Something that was already broken is not held against the change. The times can be set per target.

## Results
| Result | Meaning |
|---|---|
| `verified` | Everything that was healthy still is |
| `done` | Applied, but not proven: there was nothing to check, or it is a ConfigMap, which pods may read only when they restart |
| `undone` | Something got worse, the change was taken back, and health returned |
| `escalated` | A person has to look: it cannot be undone, the undo did not help, or health cannot be read |
| `unclear` | It is not known whether the change happened. Never repeated |

## How undo stays safe
- It takes back only the settings this change made. Other edits made since are kept.
- If someone has changed the same setting in the meantime, it stops and asks a person.
- It covers ConfigMaps, Services and Deployments. Everything else is escalated. StatefulSets are left out because Kubernetes
  does not replace a pod stuck on a bad version.
- Old values are kept in the executor's memory only, because they may contain secrets. If the executor stops half-way,
  the change becomes `unclear` and a person takes over.
- One change at a time per target, so that a problem is not blamed on the wrong one.

## Limits
It does not see wrong answers, slow responses, error rates or damaged data, or a problem that starts after the watch ends.
A real drop in demand during those seconds can look like a failure, and the change is then undone needlessly.
