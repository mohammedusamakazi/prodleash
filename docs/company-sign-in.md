# Company sign-in

Approvers can sign in with the account they already have, through any provider that supports OpenID Connect, such as
Okta, Microsoft Entra ID, Google or Keycloak. Your rules for passwords and second factors then apply here too.

**Signing in gives nobody any rights.** Who may approve is still the list in `access.yaml`. Everybody else is turned away.

```mermaid
sequenceDiagram
  participant B as Approver's browser
  participant G as ProdLeash
  participant P as Your provider
  B->>G: Sign in with your company account
  G-->>B: Go to the provider
  B->>P: Password and second factor
  P-->>B: One-time code
  B->>G: The code
  G->>P: Exchange the code
  P-->>G: Signed proof of who this is
  G->>G: Is this person in access.yaml?
  G-->>B: Signed in for 8 hours
```

## Set it up
> Needs a version after v0.2.0.

**1. Register ProdLeash at your provider** as a web application with a client secret, and this redirect address:

```text
https://prodleash.example.com/login/company/callback
```

**2. List the approvers** in `access.yaml`, each with exactly one way to sign in:

```yaml
people:
  asha:
    email: asha@example.com
  ben:
    subject: 00u1a2b3c4 # the provider's own id for this person
```

`email` only works if the provider marks the address as verified (`email_verified`). **Microsoft Entra ID usually does not,
so use `subject` there.** Ask a person without an entry to sign in once: the gateway's log then shows their `sub`. A subject
also stays correct when an address is later given to somebody else.

**3. Add the client secret** to the Secret from the [installation](install.md), as `oidc-client-secret`.

**4. Set the values**, and upgrade:

```yaml
oidc:
  issuer: https://login.example.com # exactly as the provider writes it
  clientId: prodleash
  publicUrl: https://prodleash.example.com
```

## Removing somebody
Signing out somebody at the provider does not end a session that is already open here; it lasts up to 8 hours. To remove an
approver at once, delete them from `access.yaml` and restart the gateway.

## How it was tested
CI signs in at a real provider, [Dex](https://dexidp.io). Other tests try to get in with tokens that are forged, expired or
meant for another application or browser. **It has not been tried with Okta, Entra ID or Google yet.**
