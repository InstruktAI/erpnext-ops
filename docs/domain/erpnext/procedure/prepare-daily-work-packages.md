---
description: Prepare the next working day's confirmed jobs for the people doing them and carry each handover forward once.
visibility: local
---

# Prepare Daily Work Packages — Procedure

## Required reads

- [erpnext/spec/agent-surface](../spec/agent-surface.md)
- [erpnext/concept/business-activity-trail](../concept/business-activity-trail.md)
- [erpnext/policy/operating-disciplines](../policy/operating-disciplines.md)

## Goal

The crew can start the next working day knowing what is ready, what remains and who
can resolve a blocker. A change to the plan leaves one current account of the job.

## Preconditions

- The company chooses its planning cutoff, working calendar, responsible planner,
  reporting convention and the internal channel for each customer. It authorizes
  the audience and the work details each channel may receive.
- The scheduled round reads ERPNext with the company's own limited access. It can
  reach the intended channel and check prior delivery. Handle a member's own requests
  separately under that person's permissions.

## Steps

### 1. Find the confirmed plan

<!-- planned-change:calendar-task-crew-and-work-site -->
Use the company's local date and working calendar. Read the next working day's
approved plan from the projects and tasks, including changes since the last round.
Check the customer, job, planned interval, site and confirmed crew. A deadline,
time entry or general assignment alone does not establish a site visit.
Keep unscheduled work available for questions without putting it on the plan.
<!-- change:calendar-task-crew-and-work-site -->
Use the company's local date and working calendar. Read the next working day's
approved plan from the projects and tasks, including changes since the last round.
Check the customer, job, planned interval, site and confirmed crew. Interval, site and
crew are those on the task (`erpnext/procedure/schedule-work`). A deadline, time entry
or general assignment alone does not establish a site visit.
Keep unscheduled work available for questions without putting it on the plan.
<!-- /planned-change:calendar-task-crew-and-work-site -->

### 2. Establish what remains

Compare the agreed outcomes and quantities with the latest confirmed work on the
same job. Distinguish today's increment from a running total. Count a shared result
once even when several people report it. Keep work awaiting acceptance separate.
Check dependencies, material availability, access and confirmed availability.
Separate work ready to start from blocked work and name who can clear each blocker.
Missing or conflicting evidence stays open. Ask the responsible person about the
disputed part only. Keep other confirmed work moving.

### 3. Prepare one brief for each job and workday

Put the date and project first. Give the crew the intended result, timing, work site
as permitted, completed and remaining work, what to bring and blockers. Include only
details cleared for everyone who can see that channel. Link to the exact ERPNext
record for an action. A link leaves the record's access rules in force. Give the
essential instructions in the message so a person without a storage account can
still start. Share material only through an authorized route for that audience.
Keep private hours, personal observations, location history and financial details
out of the brief.

### 4. Deliver once and keep the handover together

Verify the customer's internal channel and audience against the company record.
Before posting, check the job, date and prior delivery. Reuse an existing dated
thread for that job when possible. A late change identifies what it replaces and
who needs to know. Keep other projects for the same customer in their own dated
threads there. Keep a company-wide notice to the consequence for other crews.
Reply to ad hoc job questions where raised within the speaker's rights and the
audience's access. Obtain the sender's agreement to the destination and wording
before relaying any private update.

### 5. Carry reports into the next plan

Where the company requires a daily check-in, use what each person already reported.
Ask only for the missing outcome, remaining work or blocker. A person may add an
observation independently or confirm they have nothing to add. The designated lead
confirms the crew's shared result where the company uses that arrangement.
Keep individual hours and their confirmation private under the existing hours
process. Record a member's report against the job under their own permissions,
preserving attribution, corrections and the reason when given. Follow the normal
recording procedure for each business action. Keep the original plan distinct
from the actual outcome. Raise unresolved commitments with the planner and leave
changes to staffing, priorities and customer promises with the authorized person.

## Outputs

- A dated brief or a clearly identified missing delivery, with each job's status
  and supporting records available to the next round.
- Open questions and blockers with the responsible person and the next check.

## Recovery

- Missing or ambiguous customer, channel, assignment or access prevents only the
  affected delivery. Resolve it privately with the planner. Never send the package
  to a wider channel as a fallback.
- If a send or record change has an uncertain outcome, establish what arrived or
  was saved before repeating it. If that cannot be established, leave it open.
- A missed report leaves progress unknown. Follow up privately without treating
  silence or recorded hours as completion. Bring urgent concerns to the responsible
  person immediately.

## See Also

- [erpnext/procedure/project-work-to-invoice](project-work-to-invoice.md)
- [erpnext/procedure/record-work-hours](record-work-hours.md)
- [erpnext/procedure/record-material-request](record-material-request.md)
