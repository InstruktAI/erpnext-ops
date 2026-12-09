---
description: Record material a person flags as needed or running low as a purchase material request so whoever orders can see the open list, and keep open requests readable by everyone on site.
activation_trigger: Use when a person explicitly mentions you to say material is needed, running low, or should be ordered, asks which material requests are open, or wants to change a draft material request they recorded.
delivered_by: [worker-own-hours-and-material-requests]
---

# Record Material Request — Procedure

## Required reads

- [erpnext/procedure/apply-native-operation](apply-native-operation.md)

## Goal

Material a person flags as needed or running low is recorded once as a purchase material
request carrying the item, the quantity, the job when there is one, and who asked, so
company admins can order from the open list and colleagues can check what is already
requested without seeing prices.

## Preconditions

- The person explicitly addressed or mentioned the agent; no channel is treated as an
  automatic material-request intake.
- The agent is connected to the company's site under the signed-in person's ERPNext login.
- The material and quantity are clear enough to resolve against existing items; otherwise ask
  before recording (or leave a follow-up when no existing item fits).

## Steps

### 1. Resolve the material and the quantity

Resolve each material the person names to one existing item by its name or code, and take
the quantity in the item's own unit. When the material or quantity is unclear, or several
items fit, ask in the person's own terms before writing anything. When no existing item
fits, record no material request for it and leave a follow-up naming what was asked for,
how much, for which job if any, and who asked — a new item is created by whoever maintains
the company's materials.

### 2. Resolve the job and the requester

If the person named a job, resolve the project from its name, customer, or place; when
several projects fit, ask which job. When no job was named (general stock running low),
leave the project empty. Establish the requester from the signed-in person (their staff
record or login), or the person named when a company admin records a request on a
colleague's behalf.

### 3. Establish that it is not already requested

Search open draft and submitted purchase Material Requests for the same item and job
(`erpnext/procedure/resume-from-native-state`). When an open request already covers what
was asked for, tell the person what is already open instead of creating a duplicate.

### 4. Record the purchase Material Request as a draft

Create one purchase `Material Request` (`material_request_type = Purchase`) for the report
with the company, required-by date (the date the person named, or today when none was
named), and each item line (item, quantity, unit, project if any, and target warehouse when
the company keeps one or the person named it), then add a comment on the request through the
dedicated comment action (`erpnext/policy/operating-disciplines`) naming who asked alongside
the person's words so whoever orders sees the requester clearly. Leave it as a draft under a
`Worker` login (`erpnext/procedure/apply-native-operation`); a company admin who is ready to
place the request in the open ordering queue may submit it.

### 5. Confirm

Read the record back and confirm in one sentence: what was requested, how many, for which
job (if any), and that it is recorded for ordering. Under a `Worker` login, price fields
read back as zero because prices are hidden (`erpnext/spec/access-profiles`) — never quote
hidden prices as real amounts.

### Checking, correcting, and ordering

Anyone holding the `Worker` or `Company Admin` profile can read open material requests to
see what has already been flagged. A worker edits their own draft; a company admin reviews
open requests, submits drafts as needed, and creates purchase orders from them
(`erpnext/procedure/apply-native-operation`).

## Outputs

- One draft purchase `Material Request` per report carrying item, quantity, job (if any),
  and requester, visible on the open list.
- A follow-up for material that matched no existing item.

## Recovery

- Unclear item or quantity: ask one focused question naming only what is missing before
  recording anything.
- ERPNext refuses a stock item without a target warehouse: resolve the company's stock
  location from what the site holds; when more than one fits and no default is set, ask
  which stock location the material should go to.
- ERPNext refuses for lack of permission: report the refusal plainly as the answer and
  stop; if the person explicitly asks for an access or profile change, record that wish as
  a to-do for the system administrator (`erpnext/policy/operating-disciplines`,
  `erpnext/spec/access-profiles`).

## Discipline

Act only on an explicit mention, wherever the message is posted; no channel is special.
Never invent or quote hidden prices under a `Worker` login.

## See Also

- [erpnext/spec/access-profiles](../spec/access-profiles.md)
- [erpnext/procedure/record-material-taken](record-material-taken.md)
