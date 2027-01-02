---
description: Record material a person took for a job, moved between stock locations or brought back, as a draft stock movement at the moment they report it.
activation_trigger: Use when a person says they took, used, moved or returned material, for a job or between the warehouse and a vehicle.
---

# Record Material Taken — Procedure

## Required reads

- [erpnext/procedure/apply-native-operation](apply-native-operation.md)

## Goal

Material that leaves or changes its stock location is recorded when it happens, by the
person who moved it, with the job it was for, so stock and job cost can be settled from
facts instead of memory.

## Preconditions

- The agent is connected to the company's site.
- Each material resolves to one item, and the place it was taken from to one stock location.

## Steps

### 1. Resolve the job and the material

<!-- planned-change:field-sites-and-job-history -->
Resolve the project the material is for. Resolve each material the person names to one
existing item by its name or code. When several items fit, ask which one in the person's
terms. When none fits, record nothing for that material and leave a follow-up naming what
was taken; a new item is created by whoever maintains the company's materials.
<!-- change:field-sites-and-job-history -->
Resolve the specific Job `Project` the material is for (via the scheduled visit `Task`,
physical `Service Site`, Job name, or customer) so consumed material cost lands on that
Job rather than an overarching customer project. Resolve each material the person names to
one existing item by its name or code. When several items fit, ask which one in the
person's terms. When none fits, record nothing for that material and leave a follow-up
naming what was taken; a new item is created by whoever maintains the company's materials.
<!-- /planned-change:field-sites-and-job-history -->

### 2. Resolve where it came from and how much

Take the quantity in the item's own unit. Take the stock location from what the person
says; when the company keeps stock in one place, that place; otherwise ask.

### 3. Establish that it is not recorded yet

Search the person's material records for that day, job and item
(`erpnext/procedure/resume-from-native-state`).

### 4. Record the movement as a draft

Record one stock movement for the report: material taken for a job leaves its location for
that project; material moved between locations names both; material brought back returns to
its location. Put the person's words in its remarks. Leave it as a draft.

### 5. Confirm

Read the draft back and confirm in one sentence: what, how many, from where, for which job.

### Settling the drafts

Submitting a movement changes stock and its value in the books. A person who administers
stock submits the drafts (`erpnext/procedure/apply-native-operation`), after the stock preview
and the ledger preview show the expected effect.

## Outputs

- One draft stock movement per report, linked to the job, in the reporter's name.
- A follow-up for material that matched no item.

## Recovery

- The person corrects their own draft; a submitted movement is corrected by a person who
  administers stock.
- ERPNext refuses for lack of permission: report the refusal plainly as the answer and
  stop; if the person asks for an access change, record that wish as a to-do for the system
  administrator (`erpnext/policy/operating-disciplines`, `erpnext/spec/access-profiles`).

## See Also

- [erpnext/spec/access-profiles](../spec/access-profiles.md)

<!-- planned:field-sites-and-job-history -->
- [erpnext/procedure/plan-field-job](plan-field-job.md)
<!-- /planned:field-sites-and-job-history -->
