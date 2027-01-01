# 0007: Terraform runs in a sandbox, and code is checked before it starts

**Status:** accepted

## Context
Making a Terraform plan runs code: an `external` data source starts any program, and `file("/proc/self/environ")` reads the
credentials of the process. Whoever can have a commit planned can therefore try to steal what the planner holds.

## Decision
- Only commits that are already on the target's main branch are planned. An agent names a commit; it sends no code.
- The code is read first. Anything that can start a program, reach a file outside its folder, or bring another provider,
  module or state is refused. What the check does not know is refused too.
- Terraform runs in a container of its own. It has the cloud credentials, but no database password, no token for the code
  and no ProdLeash settings. To plan, those credentials can only read.
- Providers are part of the image. Nothing is downloaded.
- The sandbox sits beside its planner or executor and listens on a socket that only they share. A sandbox with a network
  address would need protection of its own, because whoever reaches the one for applying can change the cloud.

We ship OpenTofu, because it runs the same code and its licence has no limits on use.

## Consequences
- Modules from a registry do not work. They have to be copied into the folder.
- Some harmless code is refused, such as a file name that is put together from variables.
- The sandbox shares the network of its neighbour, so the network has to be limited for both.
- The check is not the only wall. If it misses something, the code finds credentials that can read but not write.
