---
description: Evening round that asks in each customer's channel what got done on the jobs planned that day and what is left, and how the answers get onto the job.
visibility: local
default_schedule: '0 19 * * *'
default_catch_up: skip
---

# Ask About the Day — Procedure

## Required reads

- [erpnext/spec/agent-surface](../spec/agent-surface.md)
- [erpnext/concept/business-activity-trail](../concept/business-activity-trail.md)
- [erpnext/policy/operating-disciplines](../policy/operating-disciplines.md)

## Goal

At the end of a working day the job itself says what got done and what is left, from the people
who did it. One message a day per customer is enough for that. What is planned, people read in
the calendar and on the job; this round does not send it to them.

## Preconditions

- The company turned the round on. It reads ERPNext with the company's own login and changes
  nothing there.
- Each customer with planned work has a channel inside the company, with the agent in it.

## Steps

### 1. Find the jobs of the day

Take today in the company's time zone. Read the open projects and tasks that are planned for
today and are work on a job, with their customer and the people assigned to them. A day without
any ends the round. A deadline or an office task is not a job of the day.

### 2. Ask in the customer's channel

Post one message in the channel of each customer with a job today. Name the jobs, address the
people assigned to them, and ask what got done, what is left, and what is missing for next time.
Say what the job already records for today, so nobody repeats it. Link each job. Keep hours,
prices and anything personal out of it.

Look first whether today's question is there already, and post it once.

### 3. Put the answers on the job

The agent that is answered in the channel records what a person says as a note on the task or
project, under that person's own login, with who said it. It completes a task when the person
says it is finished and may change it, and otherwise asks whoever runs the job to confirm.
Material that is missing becomes a material request (`erpnext/procedure/record-material-request`).
Work that is left stays open; when it needs another day, whoever plans decides which.

Two people who report the same result report it once. Where they differ, ask them about that
point. Hours have a round of their own (`erpnext/procedure/record-work-hours`), and hours alone
say nothing about what got finished.

## Outputs

- One question per customer channel for the jobs of the day, and the answers on those jobs.

## Recovery

- **A customer has no channel, or the agent is not in it:** tell the company's administrators
  which one. Post the question nowhere else.
- **Nobody answers:** the job keeps the state it had. The next working day's question names it as
  still open.
- **It is unclear whether the question was posted:** read the channel before posting again.

## See Also

- [erpnext/procedure/propose-hours-from-locations](propose-hours-from-locations.md)
- [erpnext/procedure/project-work-to-invoice](project-work-to-invoice.md)
