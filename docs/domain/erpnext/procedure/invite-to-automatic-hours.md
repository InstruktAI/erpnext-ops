---
description: Invite people to automatic hours with one personal message that installs, connects and starts the phone app, help them when it does not work, and take them out again.
activation_trigger: Use when an administrator wants people to join automatic hours, when a person asks to join, asks what their phone records, has trouble with the app or wants to stop, or when anyone asks where someone is or was.
visibility: local
---

# Invite to Automatic Hours — Procedure

## Required reads

- [erpnext/spec/agent-surface](../spec/agent-surface.md)

## Goal

A person who wants it has their phone record the places they work, so that their hours are
proposed to them every evening. Each person decides for themselves and can stop at any time.

## Preconditions

- The company's services include a location server, and its description names the address
  phones send to.
- Each person to invite has an active staff record with their login and the code of their
  phone in the field `attendance_device_id`.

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

Send each person this message in their own direct message, addressed by the email of their
login, in the language the company uses with them. `<address>` is the address phones send
to, percent-encoded; `<code>` is this person's code.

```
**Your hours, filled in for you**

Your phone can remember where you worked. Every evening you get your hours to check. Nothing is booked until you say yes.

1. Install the app: [iPhone](https://apps.apple.com/app/id843156974) or [Android](https://play.google.com/store/apps/details?id=org.traccar.client)
2. [Connect my phone](org.traccar.client://config?url=<address>&id=<code>&accuracy=medium&distance=75&interval=300&stop_detection=true&buffer=true), then confirm the new settings
3. [Start recording](org.traccar.client://action/start), and allow location **always**, so it also works with the app closed

Joining is your choice. Only the evening and morning round reads the places, to prepare your hours, and older places are deleted automatically. [Stop recording](org.traccar.client://action/stop) works at any moment.

Open this message on your phone. If "Connect my phone" does nothing, copy this line into your phone's browser:
org.traccar.client://config?url=<address>&id=<code>&accuracy=medium&distance=75&interval=300&stop_detection=true&buffer=true
```

### 4. Report to the person who asked

Name who received an invitation, and who did not with what is missing: a staff record, a
login on it, or a phone code. A company administrator adds the first two
(`erpnext/procedure/add-a-person`); the platform operator adds the code.

### Helping someone

- **Nothing was proposed after a working day:** on an iPhone, the location permission of the
  app is set to "Always" in the phone's settings; on Android, the app is also exempt from
  battery saving. In the app, "Continuous tracking" is on.
- **A new phone:** the same invitation works again. The old phone stops recording first,
  because two phones with one code read as one person jumping between places.
- **What is recorded:** places and times while recording is on. The person sees every
  proposal built from them first.
- **Where someone is or was:** a conversation cannot read places, for administrators
  either. Say so, and point to the hours that person approved.

### Taking someone out

The person stops at once with the stop link or by removing the app. An administrator's agent
then clears `attendance_device_id` on the staff record, which ends the proposals, and asks
the platform operator to remove the phone from the location server, which deletes the places
it recorded. The same applies when someone leaves the company.

## Outputs

- One personal invitation per person, and one report to whoever asked.
- For someone who stops: an empty code, and the removal requested from the platform operator.

## Recovery

- **A message cannot be delivered to someone:** name them in the report with the reason
  given, and leave their code out of it.
- **A code ended up where others can read it:** ask the platform operator for a new code for
  that person, then invite them again.

## See Also

- [erpnext/procedure/propose-hours-from-locations](propose-hours-from-locations.md)
- [erpnext/procedure/add-a-person](add-a-person.md)
- https://www.traccar.org/client-configuration/
