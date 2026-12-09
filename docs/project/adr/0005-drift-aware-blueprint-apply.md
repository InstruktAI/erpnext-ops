---
visibility: internal
date: 2026-12-09
number: 5
description: Apply the site blueprint only over what it last applied on a site, leaving a changed object as found and reporting it to the system administrator, who discards the change or keeps it as a declared deviation, instead of every migrate overwriting the site.
---

# Drift-Aware Blueprint Apply — ADR

## Context

`site_blueprint` delivers the `Company Admin` and `Worker` access profiles to every company
site (`project/erpnext-ops/adr/0003-site-blueprint-app`) and converges them through Frappe's
own sync at install and on every migrate. In Frappe v16.56.0 that sync writes without
looking at what the site holds:

- A customization manifest marked for migration sync is applied on every migrate. For
  `Custom DocPerm` it deletes every row of the DocType and inserts the manifest's rows;
  Frappe's source states that DocPerms have no sync and are overridden. A Property Setter
  replaces the value stored under the same key.
- A Role Profile fixture is upserted, which replaces the profile's role list.

A migrate runs on every site at every image rollout. Each one therefore returns every
governed object to the blueprint's version, whether or not the site still holds what the
blueprint last put there.

Sites do get changed by hand, under system-administrator authority. One company site was
configured by hand over several days before it ran the app, and was given access by hand
as a stopgap that the blueprint did not carry yet. A migrate reverts such a change and
tells no one: the first evidence is a person who lost access they had been given, or who
regained access that had been taken away on purpose.

The forces:

- Every company should receive the blueprint's improvements, from one source of exact
  permissions that is verified on a sandbox site before rollout.
- What a site deliberately has must not be reverted silently.
- A change to access is a deliberate act of the system administrator and stays visible as
  a choice (`erpnext/principle/role-based-access`).
- The package is company-agnostic; no company's choices live in it.
- Any `Custom DocPerm` row replaces all standard rows of its DocType, so a permission table
  is whole: two versions of it cannot be combined without first defining what combining
  them means.

## Decision

The blueprint applies only over what it last applied.

- `site_blueprint` applies its own manifests at install and on migrate, in place of
  Frappe's customization and fixture sync, one governed object at a time. A governed object
  is one of the two Role Profiles, or one governed DocType's permission table together with
  the Property Setters the blueprint owns for that DocType.
- Each apply records on the site a fingerprint of the state it left for the object.
- At the next apply the state the object has on the site decides what happens:
  - **Unchanged since the last apply.** The current blueprint is applied and its
    fingerprint recorded. On a site with no recorded apply, an object the site does not
    carry yet, or a DocType still at its standard rights, counts as unchanged.
  - **Equal to what the blueprint now ships.** It is taken as applied and nothing is
    written, so a change made by hand ahead of a release resolves itself once the blueprint
    carries the same.
  - **Anything else.** It is left exactly as found and reported once as a to-do for the
    system administrator.
- The system administrator settles a reported difference in one of two ways: discard it,
  after which the blueprint applies; or keep it as a declared deviation, a record on the
  site naming the object and the reason. A declared deviation stays in place at later
  applies and is reported again when the blueprint changes that object.

## Consequences

- A migrate no longer reverts a site's change without anyone knowing. A stopgap survives
  until the blueprint carries it and then closes by itself.
- Installing the app on a site that was configured by hand is safe by construction: what
  equals the blueprint is adopted, what differs is reported and left.
- A deliberate deviation is an explicit record with its reason, on the site it applies to.
- Every object nobody changed keeps converging on every site, so the uniform delivery of
  `project/erpnext-ops/adr/0003-site-blueprint-app` holds wherever no site chose otherwise.
- A site no longer equals the blueprint by construction. The installed version stops
  telling what access a site has; the recorded apply state does. Sandbox verification
  proves the blueprint, not the access of a site that deviates from it, so a deviating
  object needs its own read of the system administrator's reach on that site.
- A changed or declared object receives no blueprint change, including one that closes an
  access gap, until the system administrator acts. The to-do is the only signal; left
  unattended, that site stays behind on that object.
- The app owns apply code where it used Frappe's sync. Its manifests leave the folder
  Frappe syncs by itself, since Frappe applies that folder at install whatever the site
  holds, and the apply is re-verified against every Frappe version the image pins.
- A migrate no longer silently switches login renaming off again on a site where it was
  left on after an address change. That site is reported and stays as it is until the
  system administrator acts.
- Repeated migration converges unchanged objects only.

## Alternatives Considered

- **A company layer applied after the blueprint.** Each company's deliberate deviations are
  declared as an overlay that every migrate merges onto the blueprint, so a deviating
  object keeps receiving blueprint changes. Rejected for now. It has no consumer: every
  known difference on the site configured by hand either became blueprint for every company
  or concerned a DocType the blueprint does not govern. It needs a declaration format and
  merge rules over permission tables that Frappe replaces whole. And alone it still reverts
  silently whatever was changed by hand and not declared, which is the failure at hand. It
  is worth reconsidering once a durable company-specific deviation exists on a governed
  object that must keep receiving blueprint changes; the declared deviation of this
  decision is where it would attach.
- **The company layer inside the app package.** Rejected: the package and the image are
  shared by every company and carry no tenant content.
- **Keep unconditional convergence and report what a migrate overwrote.** Rejected: the
  access has already changed before anyone decides whether it should.
- **Keep unconditional convergence and forbid changes by hand.** Rejected: a stopgap ahead
  of a release is a real need, and a procedure does not make the revert visible when it is
  not followed.
