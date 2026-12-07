---
description: Issuer-verified sign-in from a person's own MCP client to an opted-in company ERPNext site, discovered from the site's MCP endpoint and advertised only where every authorization response carries the site's issuer, with unchanged behavior on sites that have not opted in.
delivered_by:
  - site-opt-in-oauth-response-issuer
---

# MCP Client Sign-In — Spec

## What it is

A person working for a company connects their own MCP client to the company's ERPNext site
by its MCP endpoint and signs in with their own ERPNext login in the browser. On a site whose
operator has opted it in, the client discovers from that endpoint the resource it is signing
in to and the site that issues its sign-in, and every authorization response the site returns
to the client's callback names the site as its issuer, so the client confirms which site
answered before it exchanges the authorization code. A site that has not opted in signs
people in exactly as the deployed Frappe release does.

Once signed in, each call runs under the person's own ERPNext user and roles
(`erpnext/spec/agent-surface`); this spec owns the discovery and sign-in exchange that
establish that user.

## Canonical fields

### Site opt-in

- **Explicit, per site.** Issuer-verified sign-in is off until a system administrator opts a
  site in. Opting in carries nothing company-specific beyond the site's own public address.
- **Canonical issuer.** An opted-in site's issuer is the HTTPS public address its operator
  configured for the site. The address a request arrives under never selects or changes it.
- **Fails closed.** When an opted-in site's configured public address is missing, is not
  HTTPS, is ambiguous, or disagrees with the address the site serves, the site issues no
  authorization code, advertises no issuer support, and identifies no MCP endpoint resource:
  sign-in is refused rather than completed without a trustworthy issuer.
- **Idempotent.** Opting a site in again, or migrating an opted-in site, leaves its sign-in
  behavior and advertised capabilities unchanged. Migration neither opts a site in nor opts
  it out.
- **Withdrawal restores.** Opting a site out returns its sign-in behavior, discovery metadata
  and authentication challenges to those of a site that never opted in.

### MCP endpoint discovery on an opted-in site

- **Resource metadata for the MCP endpoint.** The site serves protected-resource metadata
  specific to its MCP endpoint that identifies the endpoint, at the canonical issuer's
  address, as the protected resource and the canonical issuer as its authorization server.
- **Challenge points at it.** A request to the MCP endpoint that lacks valid authorization is
  challenged with a pointer to that endpoint-specific metadata at the canonical address.
- **Site-root resource unchanged.** The site-root protected-resource metadata keeps
  identifying the site root, and challenges on requests other than the MCP endpoint keep
  pointing at it.

### Authorization responses on an opted-in site

- **Advertised only where it holds.** Every authorization-server discovery document the site
  serves names the canonical issuer and advertises authorization-response issuer support, and
  the site returns that issuer with every authorization response it delivers to a client's
  callback: approval on the consent screen, approval without the consent screen because the
  client is pre-authorized or the person already holds an active grant, and denial of
  consent.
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
  consent settings behave as on a site that has not opted in.

### Sites that have not opted in

- Authorization responses, the consent screen, error responses, authentication challenges and
  every discovery document, including protected-resource metadata requested for the MCP
  endpoint, are those of the deployed Frappe release.

## Use cases

### UC-MCS1:

```gherkin
Scenario Outline: Worker signs in from their own MCP client to an opted-in company site
  Given a company site opted in to issuer-verified sign-in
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
Scenario: Worker denies an MCP client access to an opted-in company site
  Given a company site opted in to issuer-verified sign-in
  And a worker signing in from an MCP client registered with the site
  When the worker denies access on the consent screen
  Then the client's callback receives an access-denied response carrying the site's canonical issuer and the client's state
  And no authorization code is issued
```

### UC-MCS3:

```gherkin
Scenario: System administrator opts a company site in to issuer-verified sign-in
  Given a company site whose public HTTPS address is configured
  When the system administrator opts the site in to issuer-verified sign-in
  Then the site's authorization-server discovery advertises authorization-response issuer support under that address as its issuer
  And the site's MCP endpoint is described by protected-resource metadata naming the endpoint at that address and that issuer as its authorization server
```

### UC-MCS4:

```gherkin
Scenario Outline: Opted-in site refuses sign-in when its issuer cannot be trusted
  Given a company site opted in to issuer-verified sign-in whose configured public address <condition>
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
- https://www.rfc-editor.org/rfc/rfc9207
- https://www.rfc-editor.org/rfc/rfc9728
- https://www.rfc-editor.org/rfc/rfc8414
