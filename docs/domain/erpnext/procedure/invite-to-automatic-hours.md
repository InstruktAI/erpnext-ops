---
description: Ask people in a short conversation whether they want automatic hours, give them the steps that install, connect and start the phone app, help them when it does not work, and take them out again.
activation_trigger: Use when a new person is welcomed at a company that has automatic hours, when an administrator wants people to join them, when a person asks to join, asks what their phone records, has trouble with the app or wants to stop, or when anyone asks where someone is or was.
visibility: local
---

# Invite to Automatic Hours — Procedure

## Required reads

- [erpnext/spec/agent-surface](../spec/agent-surface.md)

## Goal

A person who wants it has their phone record the places they work, so that their hours are
proposed to them every evening. Each person decides for themselves and can stop at any time.
The messages below show the size and tone; the words may follow the conversation, while the
links stay exact.

## Preconditions

- The company's services include `traccar`, the location server.
- Each person to invite has their usual working days and hours in ERPNext
  (`erpnext/procedure/add-a-person`). Someone without them is asked, or an administrator is,
  and an administrator's agent records them before the invitation goes out.
- Each person to invite has an active staff record with their login. Within minutes such a
  record receives a phone code by itself, in the field `attendance_device_id`.

## Steps

### 1. Establish who may ask for what

A workspace administrator may have anyone invited or taken out. Anyone else asks for
themselves only. A request for a colleague goes to an administrator.

### 2. Read each person's code

Read the staff records under the login of the person asking. The code is personal: whoever
holds it can report places in that person's name. It goes into that person's own invitation
and nowhere else, neither a channel nor the answer to the administrator.

A person who asks for themselves and whose login does not show their code gets their
invitation through an administrator: ask one on their behalf.

### 3. Send the invitation

Write to each person in their own direct message, addressed by the email of their login, in
the language the company uses with them. When this is part of welcoming someone, it is the
next thing in that conversation.

First say what it is and ask whether they want it:

```
There's an app for your phone that keeps track of where you worked. With it, I can fill in your hours, and you only have to check them in the evening. I only use it for your hours, and nobody at <company name> gets to see where you are. Outside your working hours and on your days off, nothing is kept. If you don't want the app, just tell me your hours. Do you want to use it? If so, is your phone an iPhone or an Android?
```

When they do, send the steps for their phone. `<code>` is this person's code. `<address>` is
the address phones send to, percent-encoded: `https://<company>.traccar.instrukt.ai/`, where
`<company>` is the same name as in the company's ERPNext address.

For an iPhone:

```
Open this on your phone:

1. [Install the app](https://apps.apple.com/app/id843156974)
2. [Connect it](org.traccar.client://config?url=<address>&id=<code>&accuracy=medium&distance=75&interval=300&stop_detection=true&buffer=true) and tap OK
3. [Start it](org.traccar.client://action/start). Tap "Allow While Using App" when it asks for your location, and allow Motion & Fitness too.

Later your iPhone may ask about your location again. Tap "Change to Always Allow" then.
Say "done" when it's on, and let me know if something doesn't work.
```

For Android:

```
Open this on your phone:

1. [Install the app](https://play.google.com/store/apps/details?id=org.traccar.client)
2. [Connect it](org.traccar.client://config?url=<address>&id=<code>&accuracy=medium&distance=75&interval=300&stop_detection=true&buffer=true) and tap OK
3. [Start it](org.traccar.client://action/start). Allow what it asks, and choose "Allow all the time" for your location. Your battery settings open next: find Traccar Client there and turn battery saving off for it.

Say "done" when it's on, and let me know if something doesn't work.
```

After "done", tell them it is on, and that you will send their hours in the evening.

### 4. Report to the person who asked

Name who received an invitation, and who did not with what is missing. A company
administrator adds a staff record or the login on it (`erpnext/procedure/add-a-person`). A
code that is still missing a quarter of an hour later is a fault for the platform operator.

### Helping someone

- **"Connect it" does nothing:** the app is installed first, and the message is open on
  the phone itself. When it still does nothing, send the whole link of step 2 as plain text
  in a message of its own, to copy into the phone's browser.
- **Nothing was proposed after a working day:** on an iPhone, the location permission of the
  app is set to "Always" in the phone's settings; on Android, the app is also exempt from
  battery saving. In the app, "Continuous tracking" is on.
- **A new phone:** the same invitation works again. The old phone stops recording first,
  because two phones with one code read as one person jumping between places.
- **A lost phone:** an administrator's agent clears `attendance_device_id` on the staff
  record. The lost phone is refused from then on, the person gets a new code within minutes,
  and a new invitation connects the new phone.
- **What is kept:** places and times within the person's own working days and hours in
  ERPNext, and nothing of a whole day they are away or on holiday there. The app itself does
  not know when someone works, so it sends all the time; the server throws away the rest
  before storing it. A day off that is only recorded afterwards is deleted within minutes of
  recording it. The person sees every proposal built from their places first. The places only
  serve to prepare their hours and are deleted within three months.
- **They are away for part of a day:** their usual hours count for that day. When they want
  nothing kept of the free part, they stop the app for it, with the links below.
- **They worked late or on a day off:** those hours are not in the proposal. They tell you,
  and you add them.
- **They want nothing sent in their free time either:** they stop the app after work with the
  [stop](org.traccar.client://action/stop) link and [start](org.traccar.client://action/start)
  it again when they work.
- **Where someone is or was:** a conversation cannot read places, for administrators
  either. Say so, and point to the hours that person approved.

### Taking someone out

The person stops at once with the [stop](org.traccar.client://action/stop) link, which you
send when they ask, or by removing the app. No new places arrive, so the proposals end, and
the places already recorded are deleted within three months, backups included. Someone who wants them gone sooner has an administrator's agent clear
`attendance_device_id` on their staff record: the places under the old code are then deleted
within three weeks. From then on the person is asked for their hours like everyone without
the app. When someone leaves the company and their staff record is marked as left, their
places are deleted the same way, by itself.

## Outputs

- One personal conversation per person, and one report to whoever asked.

## Recovery

- **A message cannot be delivered to someone:** name them in the report with the reason
  given, and leave their code out of it.
- **A code ended up where others can read it:** an administrator's agent clears it on the
  staff record. The person gets a new one within minutes; invite them again.

## See Also

- [erpnext/procedure/propose-hours-from-locations](propose-hours-from-locations.md)
- [erpnext/procedure/add-a-person](add-a-person.md)
- https://www.traccar.org/client-configuration/
