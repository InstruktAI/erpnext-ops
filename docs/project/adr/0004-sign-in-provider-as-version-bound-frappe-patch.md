---
date: 2026-12-07
number: 4
description: Carry the issuer on authorization responses and MCP endpoint resource discovery as a patch set to Frappe's OAuth provider, bound to the exact Frappe version the bench image pins, instead of as a site app extension.
---

# Sign-In Provider as a Version-Bound Frappe Patch — ADR

## Context

Every company site served by the bench image must return its canonical issuer on each
authorization response (RFC 9207), advertise that in its authorization-server discovery,
serve protected-resource metadata specific to its MCP endpoint and point the MCP endpoint's
authentication challenge at it (RFC 9728). Frappe v16.56.0 does none of this, no released
Frappe version does, and nothing may wait on an upstream release. The owner's rule is to
use a supported Frappe app extension when it covers every outcome and otherwise a tightly
maintained patch bound to the exact Frappe version, applied in the image build. The
behavior holds for every site on the image, not per site.

In Frappe v16.56.0 the outcomes sit at different extension reaches:

- Approval and automatic approval run in whitelisted methods (`approve`, `authorize`),
  which an app may replace through `override_whitelisted_methods`.
- The consent page's denial target is computed inside `authorize` from the raw request and
  rendered into the page; no hook receives it.
- The discovery documents are produced in `frappe.app` and `handle_wellknown`, and the
  authentication challenge in `set_authenticate_headers` during response processing, with
  no extension point. An app can only rewrite the finished response in an `after_request`
  hook, whose exceptions Frappe logs and swallows.
- App hooks run only on sites where the app is installed.

## Decision

Realize the sign-in provider behavior as a patch set to Frappe's OAuth provider and its
authentication challenge, kept per Frappe version in this repository and applied by the
image build to the Frappe source it installed. The build refuses to produce an image when no
patch set exists for the pinned Frappe version, when the installed Frappe reports another
version, or when the patch set does not apply cleanly. No part of the behavior is carried by
`site_blueprint`.

## Consequences

- The changes sit inside Frappe's own provider, directly behind the validation that already
  runs there, and hold for every site the image serves regardless of installed apps.
- There is one artifact to re-review when Frappe changes, and an unreviewed combination
  cannot be built.
- Every Frappe version bump requires a re-derived and re-reviewed patch set before an image
  builds; the image no longer runs stock Frappe, so the relationship to Frappe moves from
  plain conformist to conformist with a bounded, version-bound patch.
- oauthlib may move within the range Frappe declares without the build guard noticing;
  acceptance on the built image, not the guard, covers that.
- When an upstream Frappe release carries native support for part of the behavior, the
  patch set for that version shrinks or disappears.

## Alternatives Considered

- **App extension in `site_blueprint`.** Replacing `approve` and `authorize` covers
  approvals, but the denial target needs `authorize`'s consent decision (pre-authorized
  client, automatic consent with an active grant, scope display) re-implemented in the app,
  a second copy of Frappe's consent rule that drifts silently. Discovery and the challenge
  need the framework's finished responses rewritten in `after_request`, where a failure
  disappears into a log. Hooks also skip sites without the app. Rejected: no supported
  extension point covers every outcome.
- **Hooks for approvals plus a patch for discovery.** Still needs a version-bound patch and
  doubles what each Frappe bump must re-review. Rejected.
- **Proxy rewriting, waiting for upstream, or contributing upstream first.** Excluded by the
  owner.

## Status

Superseded in part by ADR-0009: contributing upstream is no longer excluded, and the patch stays only until a pinned Frappe release makes it unnecessary.
