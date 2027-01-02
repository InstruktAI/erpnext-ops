---
description: Check the day's work with each crew and bring unanswered questions to the planner.
visibility: local
default_schedule: '0 19 * * *'
default_catch_up: skip
---

# Ask About the Day — Procedure

## Required reads

- [erpnext/policy/operating-disciplines](../policy/operating-disciplines.md)

## Goal

The planner can see what got done, what remains and what could hold up the next
working day.

## Preconditions

- The company has turned on the evening round. Use its own login for ERPNext.
- You can read the customer channels and their replies and set reminders for
  yourself in this session.

## Steps

<!-- planned-change:field-sites-and-job-history -->
1. Read today's planned projects and tasks classified as work on a job, with
   their customers and crews. Go through the internal customer channels
   (`#c-` unless the company uses another convention). Verify the customer and
   audience before sharing anything. Include job work that came up during the
   day. Keep office work and unclassified tasks out of the round.
<!-- change:field-sites-and-job-history -->
1. Read today's planned Job `Project` records and dated visit `Task` records
   classified as work on a job, with their physical `Service Site`, customers,
   and crews. Go through the internal customer channels (`#c-` unless the
   company uses another convention). Verify the customer and audience before
   sharing anything. Include job work that came up during the day. Keep office
   work and unclassified tasks out of the round.
<!-- /planned-change:field-sites-and-job-history -->
2. At each check, compare the discussion, including thread replies, with each
   job in ERPNext. One clear report from anyone who did the work is enough,
   even if nothing got done. Anyone can add or correct details. Count shared
   work once. Keep hours private and separate from progress.
3. Use the discussion as evidence of progress. It gives no authority to act
   for the speaker. Where the company permits, record new outcomes, remaining
   work and blockers against the job. Keep the plan intact, preserve sources
   and corrections and leave disputed details open. Tell the planner privately
   about updates you cannot record.
4. If details are missing, ask in one message per customer. Name the jobs and
   people involved. Ask only what you still need to know about work done, work
   left, materials to bring and blockers. The plan stays in the calendar.
   A written reply in the thread needs no tag for the next check. Ask people
   to tag the agent for immediate action.
5. If you are waiting for answers, set one reminder to check back in an hour.
   Repeat steps 2 and 3. If nobody has reported on a job, send each person
   who worked on it one private reminder with a link to the question. If
   reports are incomplete or disagree, ask whoever can settle just that point.
6. If questions remain, set one last reminder for an hour later. Repeat steps
   2 and 3, then tell the planner privately what is still missing and how it
   affects the next working day.

Raise urgent problems as soon as you see them. Stop as soon as every job is
accounted for. If a check runs late, pick up from the questions and reminders
already sent for that day.

## Outputs

- The day's authorized updates on the jobs in ERPNext.
- Where needed, a question in the customer's channel, private reminders to
  the crew and a private report to the planner on what remains open.

## Recovery

- If the channel is missing, ambiguous or inaccessible, tell the company's
  administrators privately. Post nowhere else.
- If you cannot read the discussion or arrange a follow-up, tell the planner
  which check failed. Only remind people when you can establish that a report
  is missing. Unreported progress stays unknown.
