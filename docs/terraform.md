# Terraform changes

An agent names a commit that is already on your main branch. ProdLeash plans it, judges the real plan, asks a person, and
applies exactly what was approved.

```mermaid
flowchart LR
  classDef ext fill:#F6F5F1,stroke:#121A2B,color:#121A2B
  classDef core fill:#121A2B,stroke:#121A2B,color:#F6F5F1
  classDef key fill:#0E7C6B,stroke:#0E7C6B,color:#F6F5F1
  A["Agent<br/>names a commit"]:::ext --> G["Gateway"]:::core
  G --> P["Planner<br/>fetches and checks the code"]:::core
  P <--> S1["Sandbox<br/>can only read the cloud"]:::key
  P --> H["A person approves<br/>this exact plan"]:::ext
  H --> E["Executor<br/>fetches, checks, plans again"]:::core
  E <--> S2["Sandbox<br/>can change the cloud"]:::key
  S2 --> C["Cloud"]:::ext
```

## What happens to a commit
| Step | What can stop it |
|---|---|
| Fetch the commit | It is not on the target's branch |
| Read the code, before anything runs it | It can start a program, read a file outside its folder, bring another provider, module or state, or contains something the check does not know |
| Plan it with OpenTofu, in the sandbox | OpenTofu reports an error, or understood something the check should have refused |
| Judge the plan with [the rules](../prodleash/analyze/terraform.py) | It destroys data or turns off a safety control in production |
| Ask people | Nobody approves within 30 minutes |
| Plan again, and compare a hash of every value | The cloud, the code, the rules or the agent's trust changed |
| Apply that second plan, then look for anything left | Anything that does not end cleanly goes to a person, and is never repeated |

**A person approves every Terraform change**, in every environment, whatever the agent's record. There is no undo.

## Set it up
**1. Two roles in the cloud for each target.** The one for planning must only be able to read: the state, and the resources in
the code. It does not need to lock the state. The one for applying can change what the code manages. To show how many
connections a database has, planning also needs `cloudwatch:GetMetricStatistics`.

**2. Add the target** to `values.yaml`:

```yaml
targets:
  shop-cloud:
    environment: prod
    terraform:
      repo: https://github.com/your-company/infrastructure.git
      branch: main
      folder: shop
      state: {bucket: your-state, key: shop, region: eu-central-1, use_lockfile: "true"}
terraform:
  access:
    shop-cloud:
      planRole: arn:aws:iam::123456789012:role/prodleash-plan
      applyRole: arn:aws:iam::123456789012:role/prodleash-apply
      gitSecret: infrastructure-read # only for a private repository: a Secret with the key token
```

The roles work on EKS. Elsewhere, use `planSecret` and `applySecret`: Secrets whose keys are `AWS_ACCESS_KEY_ID` and so on.

**3. Protect the branch.** ProdLeash trusts that whatever is on it was reviewed. An agent that can push to it can approve its
own code, and only the checks above remain.

**4. Limit the network**, with `terraform.egress`, to your database, git server, DNS and cloud. The sandbox shares the network
of its planner or executor. Without this, hostile code that gets past both checks could send out what it finds.

## What your code needs
- State in S3. What the code says about its state is replaced by the target's setting.
- Only the provider `hashicorp/aws`, in the version that is in the image (see [versions.env](../versions.env)). If the folder
  has a `.terraform.lock.hcl`, it must allow that version. For more providers, build your own image from
  [this file](../deploy/sandbox/Dockerfile) and list them in the target's `providers`.
- Modules copied into the folder, not from a registry.
- Files named directly: `file("policy.json")`, not a name put together from variables.
- Only [data sources that describe things](../prodleash/terraform/code.py). Those that read secrets or files are refused.
- No values that differ on every run, such as `timestamp()`. Their approval would always be void.

ProdLeash runs OpenTofu. Code that only works with HashiCorp's Terraform does not work here.

## Known flaws in what it ships
OpenTofu and the AWS provider contain libraries with published flaws that no release of theirs had fixed when this version
was made. They are [listed with an end date](../deploy/sandbox/trivyignore.yaml); CI fails on any other serious one.

## How it is tested
CI uses the real OpenTofu, AWS provider, sandbox and chart. **The cloud is a stand-in**
([moto](https://github.com/getmoto/moto)): it has never been tried with a real AWS account, so start with an account where
nothing matters. The [demo](../deploy/kind/terraform_demo.py) plays on every change:

| The agent proposes | What happens |
|---|---|
| A commit that makes the database server larger | **Waits for a person**, then done |
| A commit that only tidies up the database's name: "no impact" | **Blocked:** it would delete the database |
| A commit with a line that reads the credentials of whoever plans it | **Refused** before OpenTofu starts |
| A commit that is harmless, but the cloud changes before the approval | **Void:** nothing is applied |

We wrote 48 attacks on the code check before the check itself, and it refused all of them the first time. It also refused
2 of 9 ordinary examples, which is fixed. Attacking the finished check showed five more that it missed or only OpenTofu would have stopped. They are
[all tests now](../tests/terraform_code.yaml). We wrote them ourselves, so expect that there are more.
