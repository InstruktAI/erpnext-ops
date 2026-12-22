---
description: Morning and evening round that turns the places a person's phone recorded into proposed hours, sends each person their own proposal to approve, and tells administrators whose hours are still open.
visibility: local
default_schedule: '0 8,19 * * *'
default_catch_up: once
---

# Propose Hours from Locations — Procedure

## Required reads

- [erpnext/spec/agent-surface](../spec/agent-surface.md)

## Goal

Everyone who joined automatic hours receives, in their own direct message, the hours their
day appears to hold, complete enough to approve with one word. Hours are booked when the
person answers, by the agent in that person's own conversation
(`erpnext/procedure/record-work-hours`).

## Preconditions

- The round runs unattended, with the company's own login to ERPNext and to the server that
  receives the phone locations.
- Every active staff record with a login carries a phone code in `attendance_device_id`. A
  person takes part once they connected their phone with it
  (`erpnext/procedure/invite-to-automatic-hours`).

## Steps

### 1. Establish the day

Work in the company's configured time zone. A run before noon is the morning round and
covers the previous day; a later run is the evening round and covers today.

### 2. Find who takes part

List the active staff records with a login and a phone code. List the phones at the
location server and join each to its staff record: the phone's `uniqueId` equals the code.
A phone that was never heard from (`lastUpdate` is empty) belongs to someone who has not
joined; leave them out.

### 3. Read the day from the phone

Read the stops and the trips of one phone at a time. The location server looks up addresses
only for a short report, and one phone's day always is one. Traccar's `getReportsStops`
takes:

```json
{"deviceId": [12], "from": "2026-06-02T23:00:00Z", "to": "2026-06-03T23:00:00Z"}
```

The example reads 3 June in a zone one hour ahead of UTC: `from` and `to` are UTC and so is
every time in the answer. `deviceId` is a list holding the phone's number at the server,
not its code. `duration` is in milliseconds. `getReportsTrips` takes the same arguments.

Leave out what is not work by its nature: the night at one address, the person's own home,
and halts of a few minutes along a trip. A visit still going on in the evening waits for
the morning. A phone that recorded nothing for the day gives nothing to propose; a gap
inside a working day is named in the proposal as time the phone did not record.

### 4. Leave out what is already recorded

Read that person's hours for the day, drafts included, and the comments on their staff
record that answer for that day. Keep the visits and trips neither one covers. When nothing
is left, this person is done.

### 5. Match each visit to a job

Compare the address with the addresses of customers and projects, and with the tasks
planned for that person around that day. A looked-up address names the nearest known house,
street or building, which can be the neighbours, so the same street and town, together with
a job that is open there, is a match. Several
possible jobs, or none, is a question for the person who was there: name the address and
the times and ask what it was.

### 6. Send the person their proposal

Send it to that person's own direct message, addressed by the email of their login. The
agent that reads the answer knows only what this message says, so it carries:

- the date;
- one line per visit: start and end time, hours, the job in the person's own terms with
  its project's ID, and the activity;
- travel between work places as lines of their own, under the company's travel activity;
- each question from step 5 on its own line, with the times and the address as "near" it;
- that breaks are still included, and that the person can name them;
- the total, and how to answer: "yes" to approve, or what to change.

The morning message says that these hours are from yesterday and still open.

### 7. Tell the administrators, in the morning

When people had visits that ended before the previous evening's round and are still not
answered for, send the company's administrators one message naming those people and the
day. It carries names only: where someone was stays between that person and the round.
When there are none, send nothing.

## Outputs

- One proposal in the direct message of each person with unrecorded visits.
- In the morning, one message to the administrators naming the people whose hours are open.
- Silence for everyone else.

## Recovery

- **The location server or ERPNext refuses the company's login, or does not answer:** tell
  the administrators in one sentence that today's hours could not be prepared, and stop. A
  proposal built on half the information looks complete to the person approving it.
- **A staff record's code matches no phone at the server:** continue with the others and
  name that person to the administrators in the morning message, as someone whose phone the
  platform operator has to look at.
- **A phone that takes part has recorded nothing for several working days:** ask its owner
  in their direct message whether they stopped or the app was switched off, once per
  interruption.
- **Stops come back without an address:** propose the times and ask the person where they
  were.

## See Also

- [erpnext/procedure/invite-to-automatic-hours](invite-to-automatic-hours.md)
- [erpnext/procedure/record-work-hours](record-work-hours.md)
- https://www.traccar.org/api-reference/
