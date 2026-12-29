---
description: Record who is expected at which work site and when, as one dated task per interval, and keep that plan correct when the crew, the place or the time changes.
activation_trigger: Use when a person says who goes to which job or visit and when, wants to move or cancel planned work or change its crew or place, or when anyone asks who works where.
delivered_by:
  - calendar-task-crew-and-work-site
---

# Schedule Work — Procedure

## Required reads

- [erpnext/procedure/apply-native-operation](apply-native-operation.md)

## Goal

Everyone who shares the work can see who is expected where and when, from one plan in
ERPNext that is corrected there and nowhere else.

## Preconditions

- The agent is connected to the company's site.
- The person who asks may plan work; under a `Worker` login the plan can be read and not
  changed (`erpnext/spec/access-profiles`).

## Steps

### 1. Establish what was decided

Take from the person which work it is, who goes, where, and from when to when. Being
responsible for a task, having a to-do about it, belonging to the project or having worked
there before says nothing about who is expected there. When one of these four is open, record
the rest and name what is still open; ask only about what the person seems to believe is
settled.

### 2. Find the plan that exists

Resolve the project and look for its tasks in the period
(`erpnext/procedure/resume-from-native-state`). A change to planned work changes the task that
holds it. Only work that is not planned yet gets a new task.

### 3. Give every interval a task

One task holds one uninterrupted interval with one crew at one place. Two days from eight to
five are two tasks, because one task from the first morning to the last afternoon also claims
the night between them. Whole days without clock times can share a task as long as crew and
place stay the same. Put the tasks of one job in its project, and under a group task when the
job has several. Give each the task type the company uses for that kind of work: the type is
how a company tells installations and visits from office work.

Record on each task:

- `exp_start_date` and `exp_end_date`, with clock times when they were agreed. A date alone
  means the whole day; do not make up hours.
- `work_site`: the address where the work takes place. Choose the job's own address, which can
  differ from the customer's. When it is not in ERPNext yet, create the address first and link
  it to the customer. Its town is the short name of the place, so fill in the town alone there.
- `crew`: one row for each person expected there, by staff record. Take people from the staff
  of the task's company.

Leave work without an agreed date without dates. It stays on the list of open work.

### 4. Look whether the people are free

Before recording, look for approved and requested absences of each person in that period
(`erpnext/procedure/record-absence`) and for other tasks that have them in the crew at the same
time. Say what you find. Whoever plans decides what gives way.

### 5. Record and read back

Write the task and read it back. Writing `crew` replaces the whole crew, so always send everyone
who is expected, not only the person who joins. Confirm in one sentence: what, where, who, from
when to when.

### Changing the plan

- **Another time, place or person:** change the same task. A new task beside the old one shows
  the work twice.
- **One day of several changes:** change that day's task.
- **It does not take place:** set the task to `Cancelled`. Without a new date yet, clear the
  dates and the crew instead.
- **It is done:** set the task to `Completed`. What people really worked is in their hours
  (`erpnext/procedure/record-work-hours`); the plan is not rewritten to match it.
- **A project was duplicated:** ERPNext copies the dates, the crew and the work site of every
  task. Give the copies their own plan before anyone reads them as agreed.

### Where the plan is seen

A company can have its planned work shown in an outside calendar
(`erpnext/spec/calendar-projection`). The calendar follows the tasks by itself and is not
written to. Which details it shows is the company's decision, made with the system
administrator.

### Asking who works where

Answer from the open tasks whose interval overlaps the period asked about, with their crew and
work site. Say which planned work still has no crew or no place.

## Outputs

- One task per planned interval with its time, its work site and its crew, or with what is
  still open named to the person who plans.

## Recovery

- **Several people or addresses fit the name:** ask which one, in the person's own terms.
- **ERPNext refuses the dates:** they fall outside the project or after the end of the group
  task. Tell the person which limit it is; moving a project's own dates is their decision.
- **ERPNext refuses for lack of permission:** the plan belongs to those who run the work.
  Offer to leave them a note with the wish (`erpnext/concept/business-activity-trail`).
- **Someone from another company of the group helps out:** a task holds the crew of its own
  company. Plan that person's work on a task of the company that employs them.

## See Also

- [erpnext/procedure/project-work-to-invoice](project-work-to-invoice.md)
- [erpnext/procedure/offer-to-installation](offer-to-installation.md)
