---
description: Record the hours a person worked on a job under their own staff record at the moment they report them, and keep them correctable by that person.
activation_trigger: Use when a person says how long they worked somewhere, asks which hours are logged for them or for a job, wants to correct hours they logged, or answers a message that proposes hours or asks for them.
---

# Record Work Hours — Procedure

## Required reads

- [erpnext/procedure/apply-native-operation](apply-native-operation.md)

## Goal

Hours a person worked are recorded once, on the job they belong to, under that person's
staff record, when the person reports them.

## Preconditions

- The agent is connected to the company's site.
- The person reporting has a staff record linked to their login.
- The job resolves to one project, or the hours are recorded with what identifies the job
  and a follow-up.

## Steps

### 1. Establish whose hours these are

Hours are recorded for the signed-in person, on their own staff record. A person who
administers staff may report hours for someone else; the record then names that person and
its description says who reported them.

### 2. Resolve the job

<!-- planned-change:field-sites-and-job-history -->
Resolve the project from what the person says: its name, the customer, the place. When
several projects fit, ask which job in the person's own terms. When none fits, record the
hours with the customer and a description of the job, and leave a follow-up for whoever
plans the work to attach them to a project.
<!-- change:field-sites-and-job-history -->
Resolve the Job `Project` (and, when the work matches a scheduled visit, its dated `Task`)
from what the person says: the visit, the physical `Service Site`, the Job name, the
customer, or the place. When several Jobs fit, ask which Job in the person's own terms. When
none fits, record the hours with the customer and a description of the job, and leave a
follow-up for whoever plans the work to attach them to a Job `Project`.
<!-- /planned-change:field-sites-and-job-history -->

### 3. Establish the time worked

The person reports a duration with breaks already taken off; take it as given. Place it on
the day they name. When they give no start time and report as they leave, end the stretch
at the moment of reporting; otherwise start it at the beginning of the working day they
name. Say which time was used.

### 4. Establish that it is not recorded yet

Search the person's hours for that day and job (`erpnext/procedure/resume-from-native-state`).
Where the site refuses an overlapping stretch (`erpnext/spec/access-profiles`), the hours are
already there or the times need the person's correction.

### 5. Record and submit

<!-- planned-change:field-sites-and-job-history -->
Record one stretch per job: the staff record, the company, the project on the record and on
its time line, the activity, the start, the hours, and what was done in the person's words.
Submit it (`erpnext/procedure/apply-native-operation`).
<!-- change:field-sites-and-job-history -->
Record one stretch per Job: the staff record, the company, the Job `Project` on the record
and on its time line (plus the scheduled visit `Task` on the time line when resolved), the
activity, the start, the hours, and what was done in the person's words. Submit it
(`erpnext/procedure/apply-native-operation`).
<!-- /planned-change:field-sites-and-job-history -->

### 6. Confirm

Read the record back and confirm in one sentence: the job, the day, the hours.

### Answering proposed hours

A proposal is an earlier message in the person's own conversation that lists hours found for
them on a day, or asks what they worked on. "Yes" reports every line that carries a job, as
if the person had said it; anything else they say changes, adds or removes lines first.
Record each line with the start, the hours, the project and the activity it names, and
travel lines under the travel activity they name. Take a break the person mentions off the
line it fell in.

Record what is clear and ask again only for the lines that still miss a job. When nothing is
left to ask, always add a comment to their own staff record that closes the time the message
covered: "Hours of 3 June checked until 19:00", with the day and the time up to which the
message covered it. Without it, a break, a shortened line, a visit that was no work or a day
off would be asked about again. Every colleague can read that comment, so it says nothing
else: not what was left out, when, or why.

<!-- planned-change:field-sites-and-job-history -->
When the person says which job an address belonged to, and neither that job nor its customer
has an address there yet, offer in one sentence to remember it, so that the next visit is
recognised: "Shall I remember this as the address of Kim's roof job?" The looked-up address
can be the neighbours', so take any correction they give. After their "yes", create an
`Address` of type `Shipping` with its link to the project alone, and the village in its
second line. ERPNext can put an address linked to the customer on that customer's invoices,
so where someone works is kept on the job.
<!-- change:field-sites-and-job-history -->
When the person says which job an address belonged to, and neither that job's `Service Site`
nor the job itself has an address there yet, offer in one sentence to remember it, so that
the next visit is recognised: "Shall I remember this as the address of Kim's roof job?" The
looked-up address can be the neighbours', so take any correction they give. After their
"yes", create an `Address` of type `Shipping` linked to the Job's `Service Site` (or to the
`Project` alone when the Job has no `Service Site`), with the village in its second line.
ERPNext can put an address linked to the customer on that customer's invoices, so where
someone works is kept on the physical site or job and never on the customer.
<!-- /planned-change:field-sites-and-job-history -->

### Correcting and asking

A person corrects their own hours: a draft is changed, a submitted record is cancelled and
recorded again as its amendment. A question about hours is answered from the records the
signed-in person's login can read — under a `Worker` login, only that person's own hours;
under a login that administers staff or projects, all staff hours (such as a person's week
or who worked on a job on a day) — using submitted records and naming any drafts separately.

## Outputs

- One submitted hours record per stretch of work, on the right job, under the right person.
- A follow-up where the job could not be resolved to a project.
- The address of a job the person confirmed, on that job's project.

## Recovery

- ERPNext refuses the record for lack of permission: report the refusal plainly as the
  answer and stop. If the person explicitly asks for an access or profile change, record
  that wish as a to-do for the system administrator
  (`erpnext/policy/operating-disciplines`); if they need a staff record set up, point them
  to a company admin (`erpnext/spec/access-profiles`).
- ERPNext refuses an overlap: read the existing stretch, tell the person what is already
  recorded, and record only what is missing.

## See Also

- [erpnext/spec/access-profiles](../spec/access-profiles.md)
- [erpnext/procedure/project-work-to-invoice](project-work-to-invoice.md)

<!-- planned:field-sites-and-job-history -->
- [erpnext/procedure/plan-field-job](plan-field-job.md)
<!-- /planned:field-sites-and-job-history -->
