---
description: Evening round that asks in each customer's channel what got done that day and what is left.
visibility: local
default_schedule: '0 19 * * *'
default_catch_up: skip
---

# Ask About the Day — Procedure

## Goal

Every job worked on today says in ERPNext what got done and what is left.

## Preconditions

- The company turned the round on, and it reads ERPNext with the company's own login.

## Steps

1. Read the projects and tasks planned for today that are work on a job, with their customer and
   the people assigned.
2. Post one message in each of those customers' channels: name the jobs and the people, and ask
   what got done, what is left and what is missing. The plan itself is in the calendar and is not
   sent.

## Outputs

- One question a day per customer with a job that day.

## Recovery

- **A customer has no channel, or the agent is not in it:** tell the company's administrators, and
  post nowhere else.
