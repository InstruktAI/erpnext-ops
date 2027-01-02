---
description: Morning and evening round that gets everyone's hours in — proposes hours from the places a person's phone recorded, asks people without recorded places what they worked on, and tells administrators whose hours are still open.
visibility: local
default_schedule: '0 8,19 * * *'
default_catch_up: once
---

# Propose Hours from Locations — Procedure

## Required reads

- [erpnext/spec/agent-surface](../spec/agent-surface.md)

## Goal

Everyone who worked has their hours in, with as little effort as possible. Someone whose
phone recorded where they were receives the hours their day appears to hold, complete enough
to approve with one word. Someone without the app, whose hours are not in yet, is asked for
them. Hours are booked when the person answers, by the agent in that person's own
conversation (`erpnext/procedure/record-work-hours`).

## Preconditions

- The round runs unattended, with the company's own login to ERPNext and to the server that
  receives the phone locations. It only reads there.
- A person uses the app once they connected their phone
  (`erpnext/procedure/invite-to-automatic-hours`).

## Steps

### 1. Establish the day

Work in the company's configured time zone. The time this run was due, which the event that
started it names, decides which round it is, also when it runs late. Due before noon, it is
the morning round and covers the previous day up to midnight. Due later, it is the evening
round and covers today up to the time it was due.

### 2. Find everyone whose hours belong in

List the active staff records with a login. Leave out people the company's knowledge says do
not record hours or keep track of their own: this round helps those who do not get to it.
Leave out people who are not in the company's messaging workspace as well, because no message
reaches them there.

List the phones at the location server. A phone's `name` is the ID of its staff record. A
phone that was never heard from (`lastUpdate` is empty) belongs to someone who does not use
the app.

### 3. Leave out what is already answered for

Read each person's hours for the day, drafts included, and the comments on their staff
record (`call_method` on `frappe.desk.form.activity.get_activity_timeline`). A comment such
as "Hours of 3 June checked until 19:00" means that everything of that day up to that time
is answered for.

### 4. Read the day from the phone

For everyone who uses the app, read the stops and the trips of one phone at a time. The
location server looks up addresses only for a short report, and one phone's day always is
one. Traccar's `getReportsStops` takes:

```json
{"deviceId": [12], "from": "2026-06-02T23:00:00Z", "to": "2026-06-03T23:00:00Z"}
```

The example reads 3 June in a zone one hour ahead of UTC: `from` and `to` are UTC and so is
every time in the answer. `deviceId` is a list holding the phone's number at the server.
`duration` is in milliseconds. `getReportsTrips` takes the same arguments.

Places are kept within the person's working hours in ERPNext only. A visit that ends with
them may have lasted longer: propose it until then, and the person adds what is missing.
A phone without places outside those hours, or on a day with leave, also half a day of it,
is working as it should.

Leave out what step 3 found answered for, and what is not work by its nature: the night at
one address, the person's own home, and halts of a few minutes along a trip. A visit still
going on in the evening waits for the morning as a whole: that person's message covers the
day up to the moment the visit began. When that leaves nothing to propose, they get no
message this evening. A gap inside a working day is named in the
proposal as time the phone did not record.

Someone's home is the `current_address` of their staff record: an address or, for a home
without one, its coordinates as `latitude, longitude`. Compare coordinates with the
`latitude` and `longitude` of a stop and with where a trip starts and ends. A stop within
about 150 metres is at home. A phone notices only after a while that it is on the move, so
the first trip of the day can start up to a kilometre from home and still be the drive from
home. Being at home is not a visit still going on: the message then covers the day up to
the time this run was due. The drives from home to the first work place and from the last
one back home are not travel between work places. Leave them out, unless the company's
knowledge says that they count as hours.

### 5. Match each visit to a job

<!-- planned-change:field-sites-and-job-history -->
Compare the address with the addresses of customers and projects, and with the tasks
planned for that person around that day. A looked-up address names the nearest known house,
street or building, which can be the neighbours, followed by its village and municipality.
In a town, the same street with a job open there is a match. In the countryside, the same
village with one job open there is a match, also when only the job's name carries the
village. Several possible jobs, or none, is a question for the person who was there: name
the full address and the times and ask what it was.
<!-- change:field-sites-and-job-history -->
Compare the address with the addresses of physical `Service Site` records (resolving open
Job `Project` records at that site), projects, and customers, and with the visit `Task`
records planned for that person around that day. A looked-up address names the nearest known
house, street or building, which can be the neighbours, followed by its village and
municipality. In a town, the same street with a job open there is a match. In the
countryside, the same village with one job open there is a match, also when only the site or
job name carries the village. Several possible jobs, or none, is a question for the person
who was there: name the full address and the times and ask what it was.
<!-- /planned-change:field-sites-and-job-history -->

### 6. Send each person their own message

Send it to that person's own direct message, addressed by the email of their login. The
agent that reads the answer knows only what this message says, so it carries the date and
the time up to which it covers the day: the time this run was due, or the start of a visit
still going on. In the morning it says that these hours are from
yesterday and still open.

**With visits or trips to propose**, it also carries:

- one line per visit: start and end time, hours, the job in the person's own terms with
  its project's ID, and the activity;
- travel between work places as lines of their own, under the company's travel activity;
- when drives from or to home were left out, one line that says so with their times, so that
  the person can add them;
- each question from step 5 on its own line, with the times and the address as "near" it;
- that breaks are still included, and that the person can name them;
- the total, and how to answer: "yes" to approve, or what to change.

**With nothing to propose, no hours recorded and nothing answered for**, it asks one short
question: what they worked on and for how long, or whether they did not work. Ask this only
for a day the person was expected to work, on which no leave request, holiday or calendar
entry says they were away the whole day. A holiday is a day that
`hrms.api.get_holidays_for_employee` returns for that person (`call_method`, with their staff
record as `employee`). Dates on any other holiday list are normal working days: a company
that works on public holidays can keep them on a list without giving anyone the day off.
Someone who has a submitted `Shift Assignment`
(`docstatus` 1) is expected on the days these cover and on no others. For someone who has
none, it is a working day of the company from the day they joined (`date_of_joining`): Monday
to Friday, unless the company's knowledge says otherwise. To someone who uses the app, add
that their phone recorded nothing, so that they can check it, except on a day with half a
day of leave: nothing is kept of such a day.

Everyone else is done and receives nothing.

### 7. Tell the administrators, in the morning

When people were asked or sent a proposal the evening before and have not answered, send the
company's administrators one message naming those people and the day. It carries names only:
where someone was stays between that person and the round. When there are none, send nothing.

## Outputs

- One message to each person from step 2 whose hours for the day are not in: a proposal to
  approve, or a question.
- In the morning, one message to the administrators naming the people whose hours are open.
- Silence for everyone whose hours are in, or who was away.

## Recovery

- **ERPNext refuses the company's login or does not answer:** tell the administrators in one
  sentence that today's hours could not be prepared, and stop.
- **The location server refuses or does not answer:** send no proposals, since one built on
  half the information looks complete to the person approving it. Ask the people without the
  app as usual, and tell the administrators in one sentence that the others could not be
  prepared.
- **Stops come back without an address:** propose the times and ask the person where they
  were.

## See Also

- [erpnext/procedure/invite-to-automatic-hours](invite-to-automatic-hours.md)
- [erpnext/procedure/record-work-hours](record-work-hours.md)
- https://www.traccar.org/api-reference/
