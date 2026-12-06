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

### 1. Create the ERPNext user

Create an ERPNext user for the person on the company's site.

### 2. Scope permissions

Assign one of the two predefined site role profiles (`erpnext/principle/role-based-access`,
`erpnext/spec/access-profiles`) rather than hand-picking roles or creating per-person
`User Permission` records:

- **Worker:** Added by a company admin through `erpnext/procedure/add-a-person` (never
  setting `Create User Permission`); the login created from the staff record holds the
  `Worker` profile without anything further being assigned.
- **Company Admin:** Assigned the `Company Admin` role profile by the system administrator
  — full business operations and configuration without `System Manager` or access/code
  administration.

### 3. Send the login email

Trigger ERPNext's welcome or password-reset email so the person can set credentials and sign
in. Verify the message reaches the outgoing queue and the recipient; a successful User write
does not prove mail delivery.

### 4. Verify access

Confirm the user holds the intended role profile, can access the intended data, and has no
per-person `User Permission` records.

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
