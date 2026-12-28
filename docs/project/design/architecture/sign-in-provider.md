---
description: Structural design for the version-bound Frappe OAuth provider patch set in the bench image — canonical issuer resolution, the issuer on authorization responses, MCP endpoint resource discovery, the build guard, and the effect of image rollout and site migration.
---

# Sign-In Provider — Design

## Purpose

Defines how the bench image owned by `project/erpnext-ops/spec/domain/site-provisioning`
realizes `project/erpnext-ops/spec/feature/site-provisioning/mcp-client-sign-in` on every
site it serves: which points of Frappe's OAuth provider change, how the canonical issuer is
resolved, how the image build binds the change to one Frappe version, and what image rollout
and site migration change on a site.

## Inputs/Outputs

### Inputs

<!-- planned-change:refresh-erpnext-stack-image -->
- **Pinned Frappe version** — `FRAPPE_VERSION` in `image/image.env`, the Frappe release the
  image build installs.
- **Patch set for that version** — `image/frappe-patches/<frappe-version>/`, the reviewed
  version-bound Frappe patches for exactly that release: for this design, the changes to
  Frappe's OAuth provider module (`frappe/integrations/oauth2.py`) and its authentication
  challenge (`frappe/app.py`), kept beside other version-bound Frappe patches owned by
  `site-provisioning` (such as query, filter-lookup, and form-navigation permission
  enforcement in `frappe/database/query.py`, `frappe/client.py`, and
  `frappe/desk/form/utils.py`, described in
  `project/erpnext-ops/design/architecture/site-blueprint-packaging`).
<!-- change:refresh-erpnext-stack-image -->
- **Pinned Frappe version** — `FRAPPE_VERSION` in `image/docker-bake.hcl`, the Frappe release
  the image build installs.
- **Patch set for that version** — `image/frappe-patches/<frappe-version>/`, the reviewed
  version-bound Frappe patches for exactly that release: for this design, the changes to
  Frappe's OAuth provider module (`frappe/integrations/oauth2.py`) and its authentication
  challenge (`frappe/app.py`), kept beside other version-bound Frappe patches owned by
  `site-provisioning` (query and filter-lookup permission enforcement in
  `frappe/database/query.py` and `frappe/client.py`, described in
  `project/erpnext-ops/design/architecture/site-blueprint-packaging`).
<!-- /planned-change:refresh-erpnext-stack-image -->
- **Site configuration per request** — the site's configured public address (`host_name`),
  Frappe's legacy `hostname` key, the `frappe` Social Login Key base URL when one exists,
  `Enable MCP` in System Settings, and the OAuth Settings metadata flags.
- **Served address per request** — the scheme and host the site sees for the request, with
  the scheme taken from the ingress' forwarded scheme header.

### Outputs

- **Bench container image** whose installed Frappe carries the patch set, or a refused build.
- **Per request on any site of the image** — authorization responses, discovery documents
  and authentication challenges as `project/erpnext-ops/spec/feature/site-provisioning/mcp-client-sign-in`
  specifies.

## Invariants

- **Bound to one Frappe version.** The image build applies the patch set kept for the pinned
  Frappe version to the Frappe source it installed, after `bench init` and before the
  runtime stage copies the bench. It refuses to build when no patch set exists for the pinned
  version, when the installed Frappe reports a different version, or when any patch in the
  set does not apply cleanly. The step is one `RUN` line in `image/Containerfile` delegating
  to a script beside `image/install_local_app.py` (`sdlc/policy/no-inline-logic`).
- **Image-wide and stateless.** The change is Frappe source in the image. It holds on every
  site the image serves whether or not `site_blueprint` is installed, and adds no site
  configuration key, DocType, fixture, setting or migration patch. Installing apps on a site
  and migrating it neither read nor write anything for it.
- **One issuer resolution.** A single resolver in Frappe's OAuth provider module decides the
  canonical issuer for the current request, and every changed point uses it. The issuer is
  trusted only when all of these hold; otherwise there is no trusted issuer:
  1. `host_name` is an absolute `https` URL with a host and optional port, and no path,
     query, fragment or user information;
  2. the legacy `hostname` key is absent or equal to it;
  3. the `frappe` Social Login Key base URL is absent or equal to it, since that value
     otherwise names the issuer in the OpenID discovery document, ID tokens and user info;
  4. the served address of the request, as Frappe's request URL renders it (scheme and host
     lower-cased by the web framework), equals it exactly.

  The emitted issuer is the configured value. Because a trusted issuer equals the served
  address exactly, every address the site derives from the request — the site-root resource,
  the site's own authorization-server entry and the endpoint URLs in the discovery documents —
  is the canonical issuer. The resolver never raises: an error while resolving counts as no
  trusted issuer.
- **Changes sit behind validation.** The issuer is resolved after Frappe and oauthlib have
  validated the authorization request and before an authorization code is created, so an
  untrusted issuer is answered directly and leaves no code behind. Only two outputs are
  changed: the redirect oauthlib builds from the validated credentials (an approval, or an
  error oauthlib itself redirects to the validated callback), and the consent page's denial
  target. The redirect of an anonymous visitor to the login page and the errors Frappe answers
  directly as JSON are untouched.
- **Issuer travels with the response.** The issuer is added to the component of the callback
  address (query or fragment) in which oauthlib placed the response it produced — the one
  carrying `code`, `error` or the issued tokens — after the callback's own query. Frappe
  hands oauthlib the validated callback and credentials without the requested response mode,
  so that component is always the grant's default for the response type (query for `code`,
  fragment for response types that return tokens), whatever `response_mode` the client sent.
  A response not carried in exactly one component, or whose component already names an
  issuer, is refused directly.
- **Denial built from validated credentials.** The consent page's denial target is the
  validated callback address with `error=access_denied`, the original state and the issuer,
  in the component the grant's own responses use for that response type, so a denial and an
  approval of the same request travel in the same component. It replaces the stock target
  that appended to the raw request's callback.
- **Discovery follows the resolver.** With a trusted issuer, the RFC 8414 authorization-server
  document and the OpenID discovery document name the canonical issuer and carry
  `authorization_response_iss_parameter_supported`. Without one, both keep their stock content
  without that field. Which documents are served stays as stock: the authorization-server
  document behind `Show Auth Server Metadata`, the OpenID discovery document as Frappe serves
  it.
<!-- planned-change:refresh-erpnext-stack-image -->
- **MCP endpoint resource metadata.** A request for exactly
  `/.well-known/oauth-protected-resource/api/v2/mcp`, when `Show Protected Resource Metadata`
  and `Enable MCP` are on and the issuer is trusted, receives the site-root
  protected-resource document with its resource replaced by the canonical issuer followed by
  `/api/v2/mcp` and the canonical issuer as the site's own authorization server, keeping any
  further authorization servers the site-root document lists. Otherwise that path keeps its
  stock answer, the site-root document. No other
  path changes, and no MCP scope is added.
- **MCP endpoint challenge.** When a response to a request for exactly `/api/v2/mcp` carries an
  authentication challenge, `Enable MCP` is on and the issuer is trusted, the challenge points
  at the endpoint's resource metadata at the canonical issuer; every other challenge stays
  stock. The challenge is set while Frappe processes the response, after the request's own
  error handling, so it never raises.
- **Aligned with upstream.** The endpoint metadata derivation (same path, resource = site
  root + `/api/v2/mcp`) and the challenge pointer have the shape Frappe's `develop` branch
  uses since commit `636c73ce8b`, so a later Frappe release carrying it is reconciled by
  shrinking that version's patch set. Site-configured MCP access roles and the MCP scope stay
  outside this design.
<!-- change:refresh-erpnext-stack-image -->
- **MCP endpoint resource metadata.** Frappe serves metadata of its own for
  `/.well-known/oauth-protected-resource/api/v2/mcp`: the site-root protected-resource document
  with the MCP endpoint as its resource and Frappe's MCP scope as the one scope to ask for. The
  patch binds that answer to `Enable MCP` and a trusted issuer; without either, the path gives
  the site-root document. The canonical issuer is the site's own authorization server in it,
  beside any further servers the site-root document lists. The document is served while
  `Show Protected Resource Metadata` is on, and no other path changes.
- **MCP endpoint challenge.** When a response to a request for exactly `/api/v2/mcp` carries an
  authentication challenge, `Enable MCP` is on and the issuer is trusted, the challenge points
  at the endpoint's resource metadata at the canonical issuer and names the same scope. Frappe
  itself does this only on a site that gives further roles access to the endpoint. Every other
  challenge stays stock. The challenge is set while Frappe processes the response, after the
  request's own error handling, so it never raises.
- **The scope belongs to the endpoint.** A token with the MCP scope works at the MCP endpoint
  and nowhere else, and a client is registered for that scope alone or for other scopes. Both
  are Frappe's rules. A client registered for the general scopes keeps working at the endpoint
  with the tokens it holds, and registers again to ask for the MCP scope.
<!-- /planned-change:refresh-erpnext-stack-image -->

## Primary flows

### Bench image build

<!-- planned-change:refresh-erpnext-stack-image -->
1. `.github/workflows/image.yml` passes `FRAPPE_VERSION` from `image/image.env` and the
   `image` build context to `image/Containerfile`.
2. In the `builder` stage, `bench init` installs Frappe at the pinned version together with the
   applications in `image/apps.json`.
<!-- change:refresh-erpnext-stack-image -->
1. `image/docker-bake.hcl` passes `FRAPPE_VERSION` and the `image` build context to
   `image/Containerfile`.
2. In the `builder` stage, `bench init` installs Frappe at the pinned version together with
   ERPNext and Frappe HR.
<!-- /planned-change:refresh-erpnext-stack-image -->
3. The patch step reads the installed Frappe version, refuses unless it equals the pinned
   version and `image/frappe-patches/<frappe-version>/` exists, checks that every patch in it
   applies cleanly, and applies them to the installed Frappe source.
4. `site_blueprint` installation and the runtime stage proceed as
   `project/erpnext-ops/design/architecture/site-blueprint-packaging` describes.

### Discovery from the MCP endpoint

```mermaid
sequenceDiagram
  participant C as MCP client
  participant S as Company site
  C->>S: POST /api/v2/mcp (no token)
  S-->>C: 401, challenge -> canonical /.well-known/oauth-protected-resource/api/v2/mcp
  C->>S: GET endpoint resource metadata
  S-->>C: resource = canonical + /api/v2/mcp, authorization server = canonical
  C->>S: GET /.well-known/oauth-authorization-server
  S-->>C: issuer = canonical, authorization_response_iss_parameter_supported
  C->>S: dynamic client registration (unchanged)
```

### Authorization

1. The browser reaches `authorize`. An anonymous visitor is sent to the login page as before.
2. Frappe and oauthlib validate the request; failures are answered directly as before.
3. The resolver runs. Without a trusted issuer the request is refused directly and no code
   is created.
4. With automatic approval (a pre-authorized client, or automatic consent with an active
   grant), oauthlib creates the code and its redirect; the issuer is added to it.
5. Otherwise the consent page renders with an approval form posting to `approve` and a
   denial target built from the validated credentials with the issuer.
6. `approve` re-validates, resolves the issuer, refuses directly without one, lets oauthlib
   create the code and redirect, and adds the issuer.
7. Code exchange, PKCE verification and token issuance run unchanged.

### Image rollout and site migration

1. The rollout owner checks, on every site the image serves, that `host_name` is the site's
   HTTPS public address and that neither `hostname` nor a `frappe` Social Login Key base URL
   disagrees with it.
2. Restarting the stack on the new image changes every site at once; nothing per site is
   enabled. The stack's migration step, which runs on every deploy, changes nothing for this
   behavior and repeats without effect.
<!-- planned-change:refresh-erpnext-stack-image -->
3. Rolling back is restarting on the previous image.
<!-- change:refresh-erpnext-stack-image -->
3. The earlier image brings the earlier behavior back. Whether it can run on a migrated database
   depends on the release, and `UPGRADING.md` says so.
<!-- /planned-change:refresh-erpnext-stack-image -->

## Failure modes

- **Frappe version changed without a reviewed patch set.** The build refuses; the bump
  waits for a patch set derived and reviewed against the new version.
- **Patch set no longer matches the Frappe source.** The build refuses on the clean-apply
  check.
- **oauthlib release change within Frappe's declared range.** The build guard does not
  notice a change in how oauthlib shapes redirects; acceptance on the built image before
  promotion does.
- **A site's public address is missing, not HTTPS, ambiguous or wrong after rollout.** Every
  OAuth authorization on that site is refused, not only MCP sign-in; its discovery lacks
  issuer support and its MCP endpoint path serves the site-root document, which
  issuer-verifying clients reject. Correcting the site's configuration restores it without a
  new image.
- **A request reaches a site under another host name.** The served address disagrees with
  the configured one and that request's authorization is refused.
- **A public address configured in another form than the site renders.** A `host_name` with
  upper-case letters, a default port or a trailing slash never equals the served address
  exactly, so the site fails closed until the value is written as the site renders it.
- **A registered callback already carries an issuer in its query.** Authorization responses
  to it are refused directly instead of carrying two issuers.
- **Upstream Frappe adds native authorization-response issuer support.** The patch set for
  that version is re-derived without its issuer part; a stale issuer patch fails the
  clean-apply check instead of producing a second issuer.

## See Also

- [project/erpnext-ops/spec/domain/site-provisioning](../../spec/domain/site-provisioning.md)
- [project/erpnext-ops/spec/feature/site-provisioning/mcp-client-sign-in](../../spec/feature/site-provisioning/mcp-client-sign-in.md)
- [project/erpnext-ops/adr/0004-sign-in-provider-as-version-bound-frappe-patch](../../adr/0004-sign-in-provider-as-version-bound-frappe-patch.md)
- [project/erpnext-ops/design/architecture/site-blueprint-packaging](site-blueprint-packaging.md)
- [project/erpnext-ops/adr/0001-frappe-mcp-server-is-the-erp-agent-surface](../../adr/0001-frappe-mcp-server-is-the-erp-agent-surface.md)
- https://www.rfc-editor.org/rfc/rfc9207
- https://www.rfc-editor.org/rfc/rfc9728
- https://www.rfc-editor.org/rfc/rfc8414
