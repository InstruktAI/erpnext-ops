---
description: Add a person to the company — a staff record, a Worker login created from it without per-person access records, and what their colleagues need to know about them — when a company admin asks for it.
activation_trigger: Use when a company admin says a person joins the company, asks how to add an employee or a worker, or asks why a colleague cannot log in or log their work.
---

# Add a Person — Procedure

## Required reads

- [erpnext/procedure/apply-native-operation](apply-native-operation.md)

## Goal

A person who joins the company has a staff record and their own login with the site's
`Worker` access (`erpnext/spec/access-profiles`), no per-person `User Permission` records,
and the details their colleagues need to work with them.

## Preconditions

- The agent is connected to the company's site under a `Company Admin` login
  (`erpnext/spec/access-profiles`).
- The company has workers, by what it states about itself.

## Steps

### 1. Establish who joins and that they are not there yet

Take the person's name, the e-mail address their mail goes to, their job and the day they
start. Search the staff records and the logins for that name and address
(`erpnext/procedure/resume-from-native-state`). A staff record that exists is continued from
where it stands.

### 2. Ask what the staff record needs and what colleagues need

Ask for what ERPNext requires on a staff record: the person's gender and their birthday.
Ask who should be called if something happens to them: the name, the phone number and how
that person is related. Where the company works on location, also ask whether there is
anything about their health that their colleagues should be able to tell a medic, such as an
allergy, a condition or their blood type, and take only what the person wants their
colleagues to know. Offer to record a few lines about themselves for their colleagues
(`erpnext/spec/access-profiles`).

### 3. Add the staff record

Create the staff record for the company with what steps 1 and 2 gave, ensuring
`Create User Permission` (`create_user_permission`) is **never set** (left off / `0`), and
read it back (`erpnext/principle/role-based-access`, `erpnext/spec/access-profiles`).

<!-- planned-change:site-blueprint-app -->
### 4. Create the login from the staff record

Create the person's login from the staff record with ERPNext's own method for it — without
setting `Create User Permission` — and read back that the staff record names the login, that
no `User Permission` record was created for it, and whether the login holds the site's
configured `Worker` access (`erpnext/spec/access-profiles`).

### 5. Confirm or report incomplete access

- **When step 4 confirmed `Worker` access is present:** Tell the company admin that the
  person is added and what the person can do once signed in: log their hours, the material
  they take and when they are away. Say that ERPNext mails the person a link to set a
  password when it creates a login, that this login cannot see whether that mail went out,
  and that the person confirms receiving it.
- **When step 4 found that the site did not assign `Worker` access on staff-login
  creation:** Do not treat onboarding as complete or tell the company admin that the person
  can already log hours, materials, or absences once signed in. Report clearly that the
  staff record and login exist without per-person `User Permission` records, and that
  `Worker` access is still missing and needs the system administrator to complete it before
  the person can work in ERPNext.
- In either case, if the company admin explicitly asks to grant `Company Admin` instead of
  `Worker`, record that wish as a to-do for the system administrator
  (`erpnext/policy/operating-disciplines`).

## Outputs

- When `Worker` access is confirmed: a staff record for the person, linked to their own
  `Worker` login with no per-person `User Permission` records, and the company admin knows
  the person still has to confirm the mail with the link.
- When the site did not assign `Worker` access on staff-login creation: a staff record
  linked to the created login with no per-person `User Permission` records, and a clear
  incomplete-access report awaiting system administrator completion (never reported as
  completed `Worker` access).
<!-- change:site-blueprint-app -->
### 4. Create the login from the staff record

Create the person's login from the staff record with ERPNext's own method for it — without
setting `Create User Permission` — so the login receives the `Worker` Role Profile
automatically (`erpnext/spec/access-profiles`), and read back that the staff record names
the login, that no `User Permission` record was created for it, and that the login holds
`Worker`.

### 5. Confirm

Tell the company admin that the person is added and what the person can do once signed in:
log their hours, the material they take and when they are away. Say that ERPNext mails the
person a link to set a password when it creates a login, that this login cannot see whether
that mail went out, and that the person confirms receiving it. If the company admin
explicitly asks to grant `Company Admin` instead of `Worker`, record that wish as a to-do
for the system administrator (`erpnext/policy/operating-disciplines`).

## Outputs

- A staff record for the person, linked to their own `Worker` login, with no per-person
  `User Permission` records.
- The company admin knows the person still has to confirm the mail with the link.
<!-- /planned-change:site-blueprint-app -->

## Recovery

- **ERPNext refuses to create the login.** When a login with that address already exists,
  continue from the existing login. When ERPNext refuses for lack of permission, report the
  refusal plainly as the answer and stop; record a to-do for the system administrator only
  if the person explicitly asks for an access change
  (`erpnext/policy/operating-disciplines`).
- **The mail did not arrive.** Where the site lets people sign in with a password, tell the
  person to request a new link for their address on the site's sign-in page. Otherwise
  record the wish for a new link for the system administrator
  (`erpnext/policy/operating-disciplines`).
- **The address given for the person was wrong.** A login's address changes on every side
  at once, under system administrator authority (`erpnext/policy/operating-disciplines`).
- **The person leaves the company.** Mark their staff record as left; ERPNext switches
  their login off (`erpnext/spec/access-profiles`).

## See Also

- [erpnext/principle/role-based-access](../principle/role-based-access.md)
- [erpnext/spec/access-profiles](../spec/access-profiles.md)
- [erpnext/procedure/resume-from-native-state](resume-from-native-state.md)
- [erpnext/policy/operating-disciplines](../policy/operating-disciplines.md)
- https://github.com/frappe/frappe/blob/v16.56.0/frappe/core/doctype/user/user.py
- https://github.com/frappe/frappe/blob/v16.56.0/frappe/www/login.html
