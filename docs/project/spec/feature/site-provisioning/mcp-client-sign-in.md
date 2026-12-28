---
description: Issuer-verified sign-in from a person's own MCP client to a company ERPNext site, discovered from the site's MCP endpoint, with the site's issuer on every authorization response it returns and refusal when the site's public address cannot be trusted.
---

# MCP Client Sign-In — Spec

## What it is

A person working for a company connects their own MCP client to the company's ERPNext site
by its MCP endpoint and signs in with their own ERPNext login in the browser. From that
endpoint the client discovers the resource it is signing in to and the site that issues its
sign-in, and every authorization response the site returns to the client's callback names
the site as its issuer, so the client confirms which site answered before it exchanges the
authorization code. Every company site this project's ERPNext image serves behaves this way;
no per-site switch turns it on or off.

Frappe's own MCP and OAuth metadata settings still decide whether a site serves its MCP
endpoint and each discovery document; whatever the site serves follows this contract. Once
signed in, each call runs under the person's own ERPNext user and roles
(`erpnext/spec/agent-surface`); this spec owns the discovery and sign-in exchange that
establish that user.

## Canonical fields

### Site issuer

- **Canonical issuer.** A site's issuer is the HTTPS public address its operator configured
  for the site. The address a request arrives under never selects or changes it.
- **Fails closed.** When a site's configured public address is missing, is not HTTPS, is
  ambiguous, or disagrees with the address the site serves, the site issues no authorization
  code, advertises no issuer support, and identifies no MCP endpoint resource: sign-in is
  refused rather than completed without a trustworthy issuer.
- **Stable across migration.** Migrating a site neither changes its issuer nor its sign-in
  behavior; both follow from the image the site runs and its configured public address.

### MCP endpoint discovery

<!-- planned-change:refresh-erpnext-stack-image -->
- **Resource metadata for the MCP endpoint.** A site that serves its MCP endpoint and shows
  protected-resource metadata serves metadata specific to that endpoint, identifying the
  endpoint at the canonical address as the protected resource and the canonical issuer as its
  authorization server.
<!-- change:refresh-erpnext-stack-image -->
- **Resource metadata for the MCP endpoint.** A site that serves its MCP endpoint and shows
  protected-resource metadata serves metadata specific to that endpoint, identifying the
  endpoint at the canonical address as the protected resource and the canonical issuer as its
  authorization server. It names one scope to ask for, which gives access to that endpoint and
  to nothing else on the site.
<!-- /planned-change:refresh-erpnext-stack-image -->
- **Challenge points at it.** A request to the MCP endpoint that lacks valid authorization is
  challenged with a pointer to that endpoint-specific metadata at the canonical address.
- **Site-root resource unchanged.** The site-root protected-resource metadata keeps
  identifying the site root, and challenges on requests other than the MCP endpoint keep
  pointing at it.

### Authorization responses

- **Issuer on every callback response.** The site returns the canonical issuer with every
  authorization response it delivers to a client's callback: approval on the consent screen,
  approval without the consent screen because the client is pre-authorized or the person
  already holds an active grant, and denial of consent.
- **Advertised where it holds.** Every authorization-server discovery document the site
  serves names the canonical issuer and advertises authorization-response issuer support.
- **Denial.** Denying consent returns an access-denied response to the client's registered
  callback carrying the issuer and the client's original state, and no authorization code.
- **Response shape preserved.** The issuer travels in the same part of the callback address as
  the rest of the response. The client's state, the registered callback address and any query
  that address already carries return unaltered. A response that already names an issuer is
  refused rather than given a second one.
- **Errors that never reach the callback.** A request whose client or callback address fails
  validation is answered by the site directly, never redirected, and carries no issuer to an
  unvalidated address.
- **Unchanged checks.** Dynamic client registration, the S256 code challenge and its verifier
  check at code exchange, the registered callback match, the client's allowed roles and the
  consent settings behave as in the Frappe release the image carries.

## Use cases

### UC-MCS1:

```gherkin
Scenario Outline: Worker signs in from their own MCP client to the company site
  Given a company site whose public HTTPS address is configured
  And a worker with their own ERPNext login
  And the worker's MCP client configured with only the site's MCP endpoint
  When the worker connects that client to the site and <consent_path>
  Then the client's callback receives an authorization code together with the site's canonical issuer and the client's state
  And exchanging that code with the client's code verifier signs the client in as the worker

  Examples:
    | consent_path |
    | approves access on the consent screen |
    | the site skips the consent screen because the client is pre-authorized |
```

### UC-MCS2:

```gherkin
Scenario: Worker denies an MCP client access to the company site
  Given a company site whose public HTTPS address is configured
  And a worker signing in from an MCP client registered with the site
  When the worker denies access on the consent screen
  Then the client's callback receives an access-denied response carrying the site's canonical issuer and the client's state
  And no authorization code is issued
```

### UC-MCS3:

### UC-MCS4:

```gherkin
Scenario Outline: Site refuses sign-in when its issuer cannot be trusted
  Given a company site whose configured public address <condition>
  When a worker signs in from an MCP client registered with the site
  Then the site issues no authorization code
  And the site's discovery neither advertises authorization-response issuer support nor identifies its MCP endpoint as a protected resource

  Examples:
    | condition |
    | is missing |
    | is not HTTPS |
    | disagrees with the address the site serves |
```

## See Also

- [project/erpnext-ops/spec/domain/site-provisioning](../../domain/site-provisioning.md)
- [project/erpnext-ops/adr/0001-frappe-mcp-server-is-the-erp-agent-surface](../../../adr/0001-frappe-mcp-server-is-the-erp-agent-surface.md)
- [erpnext/spec/agent-surface](../../../../domain/erpnext/spec/agent-surface.md)
- [project/erpnext-ops/procedure/company-site-setup](../../../procedure/company-site-setup.md)
- [project/erpnext-ops/procedure/create-site](../../../procedure/create-site.md)
- https://www.rfc-editor.org/rfc/rfc9207
- https://www.rfc-editor.org/rfc/rfc9728
- https://www.rfc-editor.org/rfc/rfc8414
