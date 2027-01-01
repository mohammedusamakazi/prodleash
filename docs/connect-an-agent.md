# Connect an agent

Any agent that speaks MCP can use ProdLeash. The connection runs next to the agent and forwards proposals to the gateway.
It holds the agent's own token and has no access to the cluster.

| Tool | What it does |
|---|---|
| `propose_kubernetes_change` | Proposes one change to one object. Returns the decision and the reasons |
| `propose_terraform_change` | Proposes to apply one commit of [Terraform code](terraform.md). Planning takes minutes, so the agent asks for the result later |
| `get_change` | Says what became of a change the agent proposed |

There is deliberately no tool to run a command, approve a change, read a secret or change the rules.

## Set it up
1. Make a token, and add its hash to `config/access.yaml` ([example](../config/access.example.yaml)).
2. Add the server to the agent's MCP settings:

```json
{
  "mcpServers": {
    "prodleash": {
      "command": "python",
      "args": ["-m", "prodleash", "mcp"],
      "env": {
        "PRODLEASH_URL": "https://prodleash.example.com",
        "PRODLEASH_AGENT_TOKEN": "..."
      }
    }
  }
}
```
3. **Take the agent's other write access away.** ProdLeash can only guard what goes through it, plus namespaces under the
   [lock](approvals.md#the-lock).

Without Python on the agent's machine, the same connection runs from the image. Use `docker` as the command, with these
arguments, and the same `env`:

```json
"args": ["run", "-i", "--rm", "-e", "PRODLEASH_URL", "-e", "PRODLEASH_AGENT_TOKEN",
         "ghcr.io/mohammedusamakazi/prodleash:0.4.0", "mcp"]
```

An agent that reads the cluster needs its own read-only account. ProdLeash does not provide one.
