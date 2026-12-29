---
date: 2026-12-29
number: 9
description: Report gaps in Frappe, ERPNext and Frappe HR upstream and carry a workaround only where honest daily use causes harm, instead of closing every gap ourselves or running upstream unchanged.
---

# Upstream First with Bounded Workarounds — ADR

## Context

The bench image carries two patches to Frappe's source, and the site blueprint replaces some
thirty methods of Frappe, ERPNext and Frappe HR and corrects what some documents store. Each
was added to hold our own contract on every site: what a Worker sees, whose amounts are
billed, how a client signs in. ADR-0004 took as given that nothing waits on an upstream release
and that contributing upstream first was excluded. Nothing said when a gap is not worth closing
here, so every gap found in upstream led to more code of ours, and every upgrade has to carry
all of it.

People at the companies are trusted colleagues. Their agents act in good faith on whatever the
system returns.

## Decision

Gaps go to the upstream project first. We carry a workaround only where honest daily use would
leak private data, produce wrong amounts or be blocked, and only until a release we pin closes
the gap. The workarounds in place stay under that same condition.

## Consequences

- Fewer new workarounds, and a stated reason to remove each one we have.
- Gaps that need a person with a login to act in bad faith stay open on our sites until
  upstream closes them.
- Reports to upstream become part of the work, with a person's approval for each one sent in
  their name.
- An upgrade reviews the workarounds in the site blueprint as it already did the patches.

## Alternatives Considered

- **Run upstream unchanged and remove what we have.** The least upkeep. An agent's ordinary
  question could then show a Worker purchase prices, margins or a colleague's identity
  documents, and a corrected draft could be billed at the rate of the earlier activity.
  Rejected.
- **Keep closing every gap ourselves.** Holds the contract against bad faith too, at a price
  each upgrade pays again, for people the companies already trust. Rejected.
- **Wait for upstream even where daily use causes harm.** Sites would leak or miscalculate for
  as long as upstream takes. Rejected.
