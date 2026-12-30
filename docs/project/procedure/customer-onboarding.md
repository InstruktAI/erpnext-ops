---
description: Set ERPNext up for a company being onboarded — the intake ERPNext needs, what each answer leads to, the site, the company's statement, its people's access, the plugin for its Claude organization and the connector, and the closing test that proves the access before the company's people start.
activation_trigger: Use when a company that works with ERPNext is being onboarded, when an onboarded company's ERPNext setup is to be brought in line with this procedure, or to find where a step of that setup stands.
---

# Customer Onboarding — Procedure

## Goal

A company's people work in the company's own ERPNext, through their own Claude and
through the company's agent, each person under their own ERPNext login. The whole
organization holds the `erpnext` plugin and receives its updates without anyone acting,
and the provider holds no seat in the company's Claude organization. What the company is
and uses in ERPNext is on record as its facts, and its access has been proven by test.

The company itself is onboarded by `ops/procedure/onboarding`: its intake, its
home on the computer, its knowledge, its messaging connector, its services and the proof
that a person is answered. That procedure runs this one where the company works with
ERPNext, before ERPNext is connected as one of the company's services.

## Preconditions

- The company is being onboarded through `ops/procedure/onboarding`, whose
  intake gave the company's name, key, business owner, organizer, and area owners with their
  canonical email addresses.
- The system administrator is present to answer the intake.
- The company has a Claude organization with an organization owner.
- The system administrator administers the GitHub organization that publishes the plugin.

## Steps

### 1. Take the intake

Ask the system administrator (confirming business-authorized access choices with the company)
these questions and take the answers as the company's facts, beside those the general intake
gave.

| Question | Fact |
| --- | --- |
| Who is authorized by the company to hold the `Company Admin` profile in ERPNext (with canonical email addresses)? | Company Admin recipient(s) |
| In which country does it operate? | Country |
| Does it have people who do its work and report it themselves? | Has workers |
| Does it work on location? | Works on location |
| Does it plan work for its people on set days? | Plans jobs |
| Which system issues its legal invoices and carries its statutory books? | Legal invoicing |

### 2. Set up what each answer leads to

| Fact | What it leads to |
| --- | --- |
| Name, key (general intake) | The site's name and the company on it (step 3) |
| Company Admin recipient(s) | Logins assigned the `Company Admin` profile in ERPNext (step 5) |
| Country | The country, currency and formats the site is set up with (step 3) |
| Has workers | Staff administration is declared for the site; workers receive the site's `Worker` access (`erpnext/spec/access-profiles`) |
| Works on location | Projects carry a place field; where the documents convention applies, the place is part of a folder's name (`erpnext/policy/documents-convention`); each new person is asked what their colleagues should be able to tell a medic (`erpnext/procedure/add-a-person`) |
| Plans jobs | A calendar for the team and one for those who run the company are proposed, previewed and turned on (`company/procedure/onboarding/calendars`, `project/erpnext-ops/procedure/calendar-publisher-operations`). Each customer with work gets a channel (`company/principle/working-in-the-open`). The evening round that asks what got done is offered with the other routines (`erpnext/procedure/ask-about-the-day`). Work appears in a calendar once its project or task has a type and both dates, so the company hears that these are filled in when a job is planned |
| Document storage and its structure (general intake) | Customers and projects carry a link field to their documents folder; the outcome of the document mapping is recorded in the company's knowledge (`erpnext/policy/documents-convention`) |
| Legal invoicing in another system | ERPNext's standard chart of accounts; invoices and payments stay closed in the company's statement until how the two systems work together is settled |
| Legal invoicing in ERPNext | The chart is decided with the company's accountant (`project/erpnext-ops/policy/chart-before-booking`) |

### 3. Create the site and the company

Create the company's site (`project/erpnext-ops/procedure/create-site`), with the
applications step 2 calls for in the same site declaration, then set the company up on it
(`project/erpnext-ops/procedure/company-site-setup`).

Read the chart of accounts the setup created before anything else depends on it: have
ERPNext accept its customer and supplier accounts as the company's defaults, and read how
it classifies customers, suppliers and stock. A chart that fails either is replaced before
the first booking (`project/erpnext-ops/policy/chart-before-booking`).

### 4. Record the company's facts and statement

Write what the company is and how it works, with its facts from the intake, in the company's
own knowledge, which the general onboarding set up (`ops/procedure/onboarding`). That is the
one place for them: the company's agent and its people's own Claude both read it there, and its
people keep it up to date themselves. The same fact in ERPNext would be a second copy that
nobody corrects.

Write the site's statement in the setting that ERPNext hands to every connecting agent
(`System Settings > AI Agents`). It opens by telling the agent to read the company's knowledge
before it does anything else, and then holds only what someone needs to work in this site:

- which parts of the business are ready in ERPNext and which are not yet;
- how the company uses its records here, such as its activity types, stages and own fields;
- where the statement is kept and who changes it: the system administrator, on a wish recorded
  as a to-do.

The generic access profiles stay with the `erpnext` skill
(`erpnext/principle/role-based-access`, `erpnext/spec/access-profiles`).

Create the company's task types before its first task. ERPNext comes with project types and
without task types, so until then no task can have one. Two are enough to begin with: work on a
job, which the whole team may see, and office work, which concerns those who run the company.
Where the task form gets a default, it is office work, so that a task nobody classified stays
with the smaller audience (`erpnext/spec/calendar-projection`).

Create the company's getting-started project in ERPNext with one open task per step still
ahead, in order (`erpnext/procedure/orient-a-person`).

### 5. Give the people their access

The site blueprint app applied during `project/erpnext-ops/procedure/company-site-setup`
already provides the predefined `Company Admin` and `Worker` Role Profiles, their DocType
and field permission fixtures, and `User.allow_rename = 0`
(`project/erpnext-ops/adr/0003-site-blueprint-app`, `erpnext/spec/access-profiles`).

Before the first login is created, fill in the site's `Welcome Mail Settings` as
`agent-admin`: the app the company's team chat runs on, and the name people address the
company's agent by there. The mail each person receives then also tells them what happens
after the password (`project/erpnext-ops/spec/feature/site-provisioning/new-person-welcome`).
Leave them empty while the company has no team chat or no agent that welcomes people in it,
and fill them in once it has both.

Ask whoever administers the team chat whether it lets everyone at the company's own mail
domain join without an invitation. If it does, fill in that domain and the web address where
people join too, and the mail tells a person on such an address to join by themselves.
Otherwise leave those two empty.

Onboard the confirmed `Company Admin` recipient(s) from step 1 and assign them the
`Company Admin` Role Profile (`erpnext/procedure/person-onboarding`,
`erpnext/spec/access-profiles`). Do not create per-person `User Permission` records.
`System Manager` stays exclusively with the system administrator's login and the dedicated
`agent-admin` login (`erpnext/principle/business-and-system`).


Create the system administrator's own login on the site under the system administrator's
canonical address, the same on every site, and grant it every enabled role of the site that
can be assigned to a login (reading those roles from the site at that moment; never hand-pick
them, and keep ERPNext's system-assigned, staff-only, and dedicated integration-only roles
such as `Calendar Publisher Read` untouched). Refresh those roles whenever an application is
installed or a role is added or enabled on the site, and repeat the system administrator's
row of the closing test in step 9.


Each person receives a mail with a link to choose their password. The link works for one
day, which the site blueprint sets (`project/erpnext-ops/design/architecture/site-blueprint-packaging`).

### 6. Give the organization the plugin

Each company has one private repository in the provider's GitHub organization, named
`company-<name>`. It is the company's home, where what the company keeps as its own
knowledge goes, and the catalog its Claude organization reads. Its catalog file lists the
`erpnext` plugin from this repository at a released version, and its updater moves that
version to the latest release.

A company's own skill is a folder in the same repository, listed in the catalog file by its
path. It is rendered from the knowledge in that repository.

Copy the catalog file and its updater from an existing company's repository into the one
the general onboarding created. Of the plugins it lists, keep only `erpnext`: the entry of
the company's own plugin is set when its knowledge is rendered. Have the owner confirm their GitHub account name, then
invite that account to the repository with administrator rights.

The owner then connects the catalog once, in the Claude organization's settings for
plugins and skills: sync from GitHub, the company's repository, automatic sync on,
and default access set to installed for everyone for both plugins, `erpnext` and the company's
own. Those settings are the
organization's admin pages on the web; a person's own plugin screen, which is all the
mobile app shows, installs for that person only. Where the dialog asks for the Claude
GitHub App on the repository, the provider approves it in the GitHub organization.

After a release of the plugin, start each catalog's updater; it also runs on its own
schedule.

### 7. Connect ERPNext

For the people's own Claude, the owner adds the company's site as a custom connector for
the organization, with the site's MCP endpoint URL
(`https://<company>.erpnext.instrukt.ai/api/v2/mcp`, or `https://<site-fqdn>/api/v2/mcp`).
Each person then connects it once and signs in with their own ERPNext login under their
canonical email address.

For the company's agent, connect ERPNext as one of the company's services through
`company/procedure/onboarding/services/erpnext` alongside
`company/procedure/onboarding/service-connection` once the site and its people's
logins exist: ensure the site's MCP endpoint
(`project/erpnext-ops/adr/0001-frappe-mcp-server-is-the-erp-agent-surface`) is declared
with `speaker_login: sign-in`, live OAuth discovery and validation are complete, and prove
that each person signs in with the ERPNext user matching the canonical email address their
messaging workspace shows for them.

### 8. Set the model

Tell the company's people which model to use for this work and have the organization's owner
set it where the Claude organization's settings offer the choice
(`project/erpnext-ops/policy/model-floor`).

### 9. Prove the access

Accept the site's access on the site itself (`erpnext/policy/operating-disciplines`,
`erpnext/spec/access-profiles`). Create one test login with the `Company Admin` Role
Profile. Where the company has workers, have that login add two staff records and create
their logins (confirming `Create User Permission` stays off, zero `User Permission`
records exist, and each login receives the `Worker` Role Profile automatically).
Under each login make the attempts below and compare the outcome with the table. Remove the
test logins and everything they created. An outcome that differs is corrected and the test
repeated before any person of the company starts. The system administrator's row is read
from the site's permission rules, changes nothing and creates nothing.

| Login | Attempt | Outcome |
| --- | --- | --- |
| Company Admin | Add a customer, a material with a value, a stock location and a project | Allowed |
| Company Admin | Change a setting of a business area and add a tax category | Allowed |
| Company Admin | Add a staff record and create its login (without `Create User Permission`) | Allowed; no `User Permission` record created |
| Company Admin | Change the company's statement in the system settings | Refused |
| Company Admin | Give a login a role or role profile, or change another person's login | Refused |
| Company Admin | Add a field to a form, a workflow or an integration, or start a bulk import | Refused |
| System Administrator | For every kind of record, compare what the roles of the system administrator's own login allow with what the site's permission rules allow to any enabled role, and list each difference with the kind of record, the action and why | Every difference is an expected built-in `Administrator`-only, record-owner, or staff-only rule; none is unexplained |
| Worker | Record and submit own hours on a project, then cancel them | Allowed |
| Worker | Read a project, a customer, a material, a stock level and another worker's material request | Allowed |
| Worker | Record a material entry or a purchase material request as a draft, and edit own draft material request | Allowed |
| Worker | Read a colleague's staff record, a material, a material request and a leave request | Shown with the birthday, the emergency contact, the health details and the reason; without the bank details, the material's value, or the material request's prices |
| Company Admin | Read the same staff record, material and material request | Shown with the bank details, the value and the material request's prices |
| Worker | Add a calendar entry and record a leave request; another worker reads the leave request | Allowed |
| Worker | Read, change, cancel or delete another worker's hours (including detail lines), or change, cancel or delete another worker's draft material entry, draft material request, calendar entry or leave request | Refused |
| Worker | Submit a material entry, submit, stop, re-open or cancel a material request, or approve own leave request | Refused |
| Worker | Rename own login to a valid address that no login holds | Refused, because renaming is switched off |
| Worker | Read an invoice, a payment or a ledger entry | Refused |
| Worker | Read a record about another person, such as their attendance | Refused |
| Worker | Create a project or a task | Refused |

### 10. Check with the company admin

With a company admin present, ask their Claude what it can do for them and what comes next.
The answer names the company's own parts of the business and the next open step, and offers
nothing the statement marks as not ready. Then have one person record something small under
their own login and read it back as another.

## Outputs

- The company's site, with its company, its people's logins and its statement of what is ready
  and how the site is used.
- The company's facts in its own knowledge.
- Access applied and proven by the closing test.
- The company's private catalog, connected to its Claude organization with automatic sync.
- The connector added for the organization and connected by each person.
- A getting-started project whose open tasks are the steps still ahead.

## Recovery

- **The owner finds only "add marketplace" and "upload plugin".** That is the personal
  plugin screen. The organization-wide install is in the organization's admin settings on
  the web. To keep working meanwhile, the owner adds this public repository there as a
  marketplace for themselves, and removes that copy once the catalog is connected.
- **The owner has no GitHub account and will not make one.** The owner uploads the
  released plugin file once for the organization and again for each release, or each
  person adds this public repository as a marketplace from their own plugin settings.
- **The owner's Claude does not mention the company.** The company's knowledge or the site did
  not reach it. Check that the catalog has synced, that the company's own plugin and the
  `erpnext` plugin are installed for everyone, and that the person has connected the site.
  Correct what is missing there, so that the company's facts keep their one place.
- **The chart fails the check after the company exists.** While the company has no ledger
  entries, replace the chart on the site's host in one transaction, after a site backup
  and a rehearsal on the sandbox with a throwaway company. Remove every record that points
  at the company's accounts and then the accounts, set the company's chart and save the
  company so that ERPNext creates the new accounts and tax templates, then have ERPNext
  set the company's default accounts. Afterwards read the company's defaults and the
  classification of customers, suppliers and stock, and bring the company's statement and
  its getting-started tasks in line.
- **The provider's own login is refused something.** Read which check refused the act.
  Where a permission rule gives the right to a role the login does not hold, give the login
  its roles again (step 5) and repeat the provider's row of the closing test. Where the
  rule is of an expected kind of step 5, or the act's own check refuses it whatever roles
  the login holds, no role changes the outcome; report the act with the check that refused
  it.
- **A password link expired before it was used.** The person gets a new one with "Forgot
  Password?" on the site's login page, or ask ERPNext to send them one.
- **A person's address was wrong, or changes.** The agent carries this out and keeps the
  sides in line; it is not left to a person. Read every place that knows the person by
  the address: the login and the staff record in ERPNext, and the person's account in the
  company's messaging app as that app reports it. In ERPNext, under the administrative
  agent login: set the `allow_rename` property setter on `User` to `1`, rename the login,
  and set the property setter back to `0`. Set it back whatever the rename did, also after
  a failure, before anything else; where it cannot be set back, stop, report that
  renaming is left on, and keep the rename as unfinished work. A rename refused with a
  database deadlock is repeated. Read back that the setting is `0`, that a rename is
  refused again, and that the staff record and the work assigned to the person name the
  new login. ERPNext moves the records the person made to the new login in the background,
  which takes minutes on a large site. Until that is done the person can miss records only
  their maker may open, and ERPNext refuses to rename or delete the login; wait for it
  before a second correction. Nothing is removed. Then the other sides: change the address where the
  agent's access reaches it, tell the person exactly what only they can change, and where
  the company's agent holds a sign-in for the person, have it ended so that the person
  signs in again under the new address. Finish by reading back that ERPNext and the
  messaging app hold the same address, and send a new link where the person has not
  signed in yet.

## See Also

- [project/erpnext-ops/policy/model-floor](../policy/model-floor.md)
- [project/erpnext-ops/policy/chart-before-booking](../policy/chart-before-booking.md)
- [project/erpnext-ops/adr/0001-frappe-mcp-server-is-the-erp-agent-surface](../adr/0001-frappe-mcp-server-is-the-erp-agent-surface.md)
- [project/erpnext-ops/adr/0002-plugin-reaches-an-organization-through-its-own-private-catalog](../adr/0002-plugin-reaches-an-organization-through-its-own-private-catalog.md)
- [project/erpnext-ops/adr/0003-site-blueprint-app](../adr/0003-site-blueprint-app.md)
- [project/erpnext-ops/spec/feature/site-provisioning/new-person-welcome](../spec/feature/site-provisioning/new-person-welcome.md)
- [project/erpnext-ops/procedure/create-site](create-site.md)
- [project/erpnext-ops/procedure/company-site-setup](company-site-setup.md)
- ops/procedure/onboarding
- company/procedure/onboarding/service-connection
- company/procedure/onboarding/services/erpnext
- [erpnext/principle/business-and-system](../../domain/erpnext/principle/business-and-system.md)
- [erpnext/principle/role-based-access](../../domain/erpnext/principle/role-based-access.md)
- [erpnext/policy/documents-convention](../../domain/erpnext/policy/documents-convention.md)
- [erpnext/procedure/person-onboarding](../../domain/erpnext/procedure/person-onboarding.md)
- [erpnext/spec/access-profiles](../../domain/erpnext/spec/access-profiles.md)
- [erpnext/procedure/orient-a-person](../../domain/erpnext/procedure/orient-a-person.md)
- https://claude.com/docs/plugins/org-sync
- https://claude.com/docs/plugins/admin
