---
description: A gap in Frappe, ERPNext or Frappe HR is reported upstream; this project works around it only when honest daily use leaks private data, produces wrong amounts or is blocked, and drops the workaround once a pinned release closes the gap.
---

# Upstream First — Policy

## Rules

- **A gap in Frappe, ERPNext or Frappe HR goes upstream.** Whoever finds that one of them
  misbehaves, or lacks something our sites need, reports it to that project and needs
  nobody's go-ahead for it. The report comes after a search for an existing one and a
  reproduction on the released version without our changes. It stands on its own there: it
  names that version, the steps with synthetic data and what was expected, and nothing about
  our companies.
- **A gap that exposes data goes upstream privately.** Each of these projects names its
  private channel in its security policy. Our public repository and its issues then say only
  that a gap was reported.
- **A workaround needs harm in honest daily use.** A person and their agent, each doing their
  work in good faith, would be shown data their role does not have, would produce a wrong
  amount, or could not do the work. The todo that builds the workaround names which of the
  three it is and the ordinary steps that lead there. It does not wait for upstream to answer.
- **Every other gap ends with its report.** That includes a gap that takes a person with a
  login to enter something false on purpose. It gets no todo and no code here.
- **A workaround takes the smallest reach that works.** Frappe's supported extension points
  come first. A patch to Frappe's source is for what none of them reaches
  (`project/erpnext-ops/design/architecture/sign-in-provider`).
- **A workaround stays until it is no longer needed.** It goes when the pinned release closes
  the gap or when the harm it prevents can no longer happen, and what shows that is named in
  the change that removes it. Until then it is kept working. Each upgrade of the bench image
  goes through all of them (`project/erpnext-ops/procedure/upgrade-bench-image`).

A workaround is code of ours that stands in for upstream behavior: a patch to Frappe's source,
a replaced method or controller, or a document hook that corrects what upstream stores. What
the site blueprint configures or adds through Frappe's own means is our product: access
profiles, permission rows, field levels, mail templates and the calendar feed.

## Rationale

Upstream maintains its fix for everyone. Ours has to be fitted and reviewed again with every
release we move to, so each one makes every later upgrade slower.

The companies' people are trusted with the work they are given, and someone with more access
settles what they draft. That trust does not cover what an agent does in good faith: it shows
whatever the system returns and passes on whatever the system computed, and the person it
works for cannot tell that either should have been different. That is where a workaround
earns its upkeep.

A public report of a gap that exposes data tells everyone how to use it before any site is
fixed.

## Scope

All work in this repository on the bench image, the site blueprint and the applications beside
it, and every todo or report about the behavior of Frappe, ERPNext or Frappe HR.

## Enforcement

Whoever files or picks up a todo checks its claim against these rules
(`sdlc/policy/todo-creation-discipline`). Build and commit reviewers do so for each new
workaround.

## Exceptions

A gap that someone without a login can use falls outside the limit on workarounds: the trust
this policy rests on is given with the login.

## See Also

- [project/erpnext-ops/adr/0009-upstream-first-with-bounded-workarounds](../adr/0009-upstream-first-with-bounded-workarounds.md)
- [project/erpnext-ops/design/architecture/site-blueprint-packaging](../design/architecture/site-blueprint-packaging.md)
- [erpnext/spec/access-profiles](../../domain/erpnext/spec/access-profiles.md)
- https://github.com/frappe/frappe/security/policy
- https://github.com/frappe/erpnext/security/policy
