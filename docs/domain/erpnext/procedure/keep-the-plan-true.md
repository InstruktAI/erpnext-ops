---
description: Take what people say about planned work — it is done, it is not happening, it moves, someone else goes — and keep the project or task in ERPNext in line with it.
activation_trigger: Use when a person says what got done or what is left on a job, answers the evening question about it, says planned work is off, late or moved, wants to plan or change who does it, or asks you to suggest a plan.
---

# Keep the Plan True — Procedure

## Required reads

- [erpnext/procedure/apply-native-operation](apply-native-operation.md)

## Goal

The plan in ERPNext is what the people who do and run the work say it is. Anyone can correct it
by saying so, in a channel or privately, and never has to do it twice.

## Preconditions

- The agent is connected to the company's site under the login of the person it answers.

## Steps

### 1. Take the plan from people

A date, a person on a job and a finished result come from something somebody said or recorded.
When the agent sees a better day or a clash with an absence, it says so as a suggestion and
leaves the record as it is until a person agrees. What nobody has decided stays open and is
called open.

### 2. Find the job

Resolve the project or task the person means and read it as it is now. Someone may have changed
it in ERPNext since it was last spoken about, and then that is the plan. When several jobs fit,
ask which one.

### 3. Record it

- **The person may change the job:** change it. Move the dates, change who is assigned, or set it
  to `Completed` or `Cancelled`, as they said.
- **The person may not change it:** put what they said on the job as a note at once, and ask
  whoever plans the work for the decision that follows from it. What someone on the job reports
  is a fact others need today, also before anyone has decided what to do about it.

Say in the note who reported it and the reason they gave. Work that did not get done stays open.
Ask when it should happen, and leave that to the person who plans.

Two people who report the same result report it once. Where they differ, ask them about that
point. Material that is missing becomes a material request
(`erpnext/procedure/record-material-request`). Hours are recorded on their own
(`erpnext/procedure/record-work-hours`) and say nothing about what got finished.

### 4. Tell who it concerns

Confirm in one sentence what the plan is now. When it changes the day of somebody who is not in
the conversation, say it where the job is discussed. What was said privately is shared only after
the person agrees to it.

## Outputs

- The job in ERPNext as the people involved described it, with a note of who said what, and an
  open question to whoever plans where a decision is needed.

## Recovery

- **ERPNext refuses the change because the job was changed meanwhile:** read it again and tell the
  person what it says now, before changing anything.
- **People disagree about the plan:** leave it as it is and ask whoever plans.
- **Someone moved an entry in the calendar itself:** the calendar only shows the plan. Ask whether
  the job should move, and move it there.

## See Also

- [erpnext/procedure/record-absence](record-absence.md)
- [erpnext/spec/access-profiles](../spec/access-profiles.md)
