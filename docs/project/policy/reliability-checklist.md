---
description: Live checks that a change to a named area must pass, each earned by a failure that really happened here.
delivered_by: [bootstrap-live-verification]
---

# Reliability Checklist — Policy

## Rules

- A verifier compares the candidate's diff with every trigger below and performs
  the check of each one that applies.
- An entry names a kind of change, the live check it requires, and the address of
  the real occurrence that earned it (`sdlc/concept/defect-evidence`).
- An entry leaves the list once a deterministic test covers it or its subject is
  gone (`sdlc/policy/live-verification`).

| Change that triggers it | Live check | Real occurrence |
| --- | --- | --- |

The list is empty: no occurrence has earned an entry.

## Rationale

A check that follows from a real failure protects something that is known to
break. A list of imagined risks grows without limit and hides those few.

## Scope

Every candidate change in this repository that is verified live.

## Enforcement

The verifier applies the list in `sdlc/procedure/lifecycle/work/verify`. The
build reviewer checks that each entry cites an occurrence that can be opened.

## Exceptions

None.

## See Also

- project/erpnext-ops/spec/verification-substrate
