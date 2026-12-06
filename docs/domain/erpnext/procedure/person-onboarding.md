---
description: Onboard a person onto a company's ERPNext site with permission-scoped access.
activation_trigger: Use when a human user needs ERPNext login access, roles, and permissions on a company's site.
---

# ERP Person Onboarding — Procedure

## Goal

A person can log into the company's ERPNext site with access scoped to the roles and data
they need.

## Preconditions

- The company's site is provisioned and the company is onboarded.
- The person's name and email address are known.
- The active operator or administrator identity has authority to create and scope users.

## Steps

### 1. Create the login through the path that matches the person's profile

<!-- planned-change:site-blueprint-app -->
Choose the creation path by which site role profile the person receives
(`erpnext/principle/role-based-access`, `erpnext/spec/access-profiles`), never creating
per-person `User Permission` records:

- **Worker:** Follow `erpnext/procedure/add-a-person` — create the staff record with
  `Create User Permission` off and create the login from that staff record. Do not
  pre-create a standalone `User` first. Where the site does not yet assign `Worker`
  access automatically on staff-login creation, the system administrator assigns the
  site's `Worker` Role Profile (or equivalent site-configured `Worker` role set) to that
  login before proceeding to Step 2.
- **Company Admin:** Under system administrator authority, create the ERPNext `User` (when
  not already present) and assign the site's `Company Admin` Role Profile (or the site's
  equivalent business role set without `System Manager` if the named profile is not yet
  installed on the site).
<!-- change:site-blueprint-app -->
Choose the creation path by which predefined site role profile the person receives
(`erpnext/principle/role-based-access`, `erpnext/spec/access-profiles`), never creating
per-person `User Permission` records:

- **Worker:** Follow `erpnext/procedure/add-a-person` — create the staff record with
  `Create User Permission` off and create the login from that staff record so it receives
  the `Worker` profile automatically. Do not pre-create a standalone `User` first.
- **Company Admin:** Under system administrator authority, create the ERPNext `User` (when
  not already present) and assign the `Company Admin` Role Profile — full business
  operations and configuration without `System Manager` or access/code administration.
<!-- /planned-change:site-blueprint-app -->

### 2. Send the login email

Trigger ERPNext's welcome or password-reset email (or confirm the invite sent by staff-record
login creation) so the person can set credentials and sign in. Verify the message reaches
the outgoing queue and the recipient; a successful User write does not prove mail delivery.

### 3. Verify access

<!-- planned-change:site-blueprint-app -->
Confirm the user holds the intended `Company Admin` or `Worker` access — the site's named
Role Profile where configured on the site, or the site's equivalent role set without
`System Manager` — can access the intended data, and has no per-person `User Permission`
records. If access does not match, do not treat onboarding as complete; correct the role
assignment or disable the user first.
<!-- change:site-blueprint-app -->
Confirm the user holds the intended `Company Admin` or `Worker` Role Profile, can access
the intended data, and has no per-person `User Permission` records.
<!-- /planned-change:site-blueprint-app -->

## Outputs

- Permission-scoped ERPNext user for the person on the company's site.
- Login email sent through ERPNext.
- Verified permission scope.

## Recovery

- If the email does not arrive, inspect the outgoing queue and site error log, confirm the
  resolved sender is a plain email address with its display name configured separately, and
  resend the native password-reset message after repair.
- If access is too broad, disable the user or revoke roles until the permission scope is
  corrected.

## Discipline

The failure mode is over-broad human access to company financial data. Create the user only
with the roles needed, verify the scope, and use ERPNext's mail path for login delivery. Do
not send passwords or secrets through chat.

## See Also

- [erpnext/concept/multi-tenancy](../concept/multi-tenancy.md)
- [erpnext/principle/role-based-access](../principle/role-based-access.md)
- [erpnext/spec/access-profiles](../spec/access-profiles.md)
