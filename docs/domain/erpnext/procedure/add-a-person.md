---
description: Add a person to the company — a staff record, a Worker login created from it without per-person access records, their usual working days, and what their colleagues need to know about them — when a company admin asks for it.
activation_trigger: Use when a company admin says a person joins the company, asks how to add an employee or a worker, or asks why a colleague cannot log in or log their work.
---

# Add a Person — Procedure

## Required reads

- [erpnext/procedure/apply-native-operation](apply-native-operation.md)

## Goal

A person who joins the company has a staff record and their own login with the site's
`Worker` access (`erpnext/spec/access-profiles`), no per-person `User Permission` records, their usual working days and hours,
and the details their colleagues need to work with them.

## Preconditions

- The agent is connected to the company's site under a `Company Admin` login
  (`erpnext/spec/access-profiles`).
- The company has workers, by what it states about itself.

## Steps

### 1. Establish who joins and that they are not there yet

Take the person's name, the e-mail address their mail goes to, their job, the agreement
they work under, such as employee or freelancer, the day they start, and which days they
usually work, from when until when. The address is the one they have in the company's
messaging app or are invited there with (`erpnext/spec/company-layout`): the company's
address for someone who gets one, their own address for someone who does not. Search the staff records and the logins for that name and address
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
Record the agreement as the staff record's employment type, with the type the site has
for it, and add that type where the site has none.

### 4. Record their working days

Record the days and hours of step 1 in ERPNext's own weekly schedule. Use the `Shift Type`
with exactly these hours, or create it with only a name and the two times. Then call
`hrms.api.roster.create_shift_schedule_assignment` with the staff record, the company, that
shift type, status `Active`, the day they start as `start_date`, an empty `end_date`, the
weekdays in `repeat_on_days` and the frequency `Every Week`. For someone who already works
at the company, `start_date` is the first day of last month, or the day they started when
that is later. Someone with other hours on some days gets one schedule for each set of
hours. ERPNext plans a `Shift Assignment` for each run of working days, 90 days from
`start_date`, and adds to them by itself. Read back that the person's
`Shift Schedule Assignment` is enabled and that their shift assignments fall on the right
days.

Where the company has automatic hours, this is what keeps a person's free time private:
their phone's locations are stored within these days and hours only
(`erpnext/procedure/invite-to-automatic-hours`).

**When someone's days or hours change later,** record it as soon as it is known, with the
first day of the new hours tomorrow at the earliest. Every day stays recorded with the hours
that applied on it:

1. Set `enabled` to 0 on each of the person's `Shift Schedule Assignment` records, so that
   they plan nothing more.
2. Cancel each of the person's `Shift Assignment` records that starts after today. One that
   started earlier and runs past today gets today as its `end_date`.
3. When the new hours start later than tomorrow, record again what applies until then. Call
   the same method with the hours that apply, tomorrow as `start_date` and the last day they
   apply as `end_date`. For someone who has not started yet, `start_date` is their first
   day. ERPNext leaves a schedule with an end date switched off, and it stays that way.
4. Record the new hours as in the first paragraph of this step, from their first day.

Read back that the person's shift assignments follow each set of hours in its own period.
ERPNext plans a period of more than 90 days in the background, so those appear a little
later. When someone's first day itself moves, correct it on the staff record and record
their hours again from there in the same way.

### 5. Create the login from the staff record

Create the person's login from the staff record with ERPNext's own method for it — without
setting `Create User Permission` — so the login receives the `Worker` Role Profile
automatically (`erpnext/spec/access-profiles`), and read back that the staff record names
the login, that no `User Permission` record was created for it, and that the login holds
`Worker`.

### 6. Confirm

Tell the company admin that the person is added and what the person can do once signed in:
log their hours, the material they take and when they are away. Say that ERPNext has mailed
the person a link to choose their password, and that you hear from the person whether the
mail arrived. If the company admin explicitly asks to grant `Company Admin` instead of
`Worker`, record that wish as a to-do for the system administrator
(`erpnext/policy/operating-disciplines`).

<!-- planned:welcome-mail-join-step-for-company-addresses -->
The mail with that link can also tell the person how they get into the company's team chat.
Read the site's `Welcome Mail Settings` to know what it told this person:

- **It says nothing about the team chat** when `team_chat` or `assistant` is empty.
- **It tells them to join by themselves** when `mail_domain` and `join_address` are filled in
  too and the person's address is at that domain. The mail gives them the web address and says
  to sign up there with this email address, so nobody has to invite them or tell them where to
  join.
- **It tells them to wait for an invitation** in every other case, which includes everyone on
  an address of their own. ERPNext does not send that invitation: a colleague invites them.

Where the site does not let you read that record, the mail tells nobody to join by themselves.

<!-- /planned:welcome-mail-join-step-for-company-addresses -->
Then welcome the person: where the company has a procedure for welcoming someone, continue
with it. It tells them what the company expects of them and what they can set up themselves.

## Outputs

- A staff record for the person, linked to their own `Worker` login, with no per-person
  `User Permission` records.
- The person's usual working days and hours in ERPNext.
- The company admin knows that the person chooses their own password through the mail.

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
