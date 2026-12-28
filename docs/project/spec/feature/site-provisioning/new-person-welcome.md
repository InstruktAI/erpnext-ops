---
description: The mail a new person gets from their company's ERPNext site — the link to choose a password, and what happens after it in the company's team chat.
---

# New Person Welcome — Spec

## What it is

Defines the mail an ERPNext site sends when a login is created for a person. It
gives the person their way into ERPNext and leads them on to the company's team
chat, where the company's assistant takes over.

## Canonical fields

- **One mail in the company's name.** The subject and the mail name the site's
  default company. The mail carries one button, with which the person chooses
  their password, and their login. The link works for one day, and the mail says
  what to do once it no longer works.
<!-- planned-change:welcome-mail-join-step-for-company-addresses -->
- **What happens next.** Under the button and the login, the mail tells the
  person in numbered steps that a second email invites them to the team chat,
  that the company's assistant writes to them there, and that they only have to
  reply. It names the app the team chat runs on, because the invitation comes in
  that app's name, and the name people address the assistant by.
- **Each company's own names.** Both names are values of the site, in its
  `Welcome Mail Settings`. A system administrator sets them.
- **Nothing is promised that is not there.** While either name is empty, the
  mail leaves the steps out and is otherwise the same.
<!-- change:welcome-mail-join-step-for-company-addresses -->
- **What happens next.** Under the button and the login, the mail tells the
  person in numbered steps how they get into the team chat, that the company's
  assistant writes to them there, and that they only have to reply. It names the
  app the team chat runs on, because an invitation comes in that app's name, and
  the name people address the assistant by.
- **Two ways into the team chat.** A team chat can let everyone with an address
  at the company's own mail domain join without an invitation. A person whose
  login is an address at that domain reads that they join by themselves, at which
  web address, and that they sign up there with this email address. Everyone else
  reads that a second email invites them.
- **Each company's own values.** The names of the team chat and the assistant,
  the mail domain and the web address to join at are values of the site, in its
  `Welcome Mail Settings`. A system administrator sets them. A `Company Admin`
  can read them, because whoever adds a person has to know what the mail tells
  that person (`erpnext/procedure/add-a-person`).
- **Nothing is promised that is not there.** While the name of the team chat or
  the assistant is empty, the mail leaves the steps out and is otherwise the
  same. While the mail domain or the web address is empty, everyone reads that a
  second email invites them.
<!-- /planned-change:welcome-mail-join-step-for-company-addresses -->
- **Fixed text.** The wording is a template, the same on every site and
  translatable like the rest of the site. No agent writes it.

## Known caveats

<!-- planned-change:welcome-mail-join-step-for-company-addresses -->
- The site sends neither the invitation nor the assistant's message. Whoever
  administers the team chat invites the person, on the address of the login
  (`erpnext/procedure/add-a-person`), and the company's agent starts the
  conversation. A site that names both while one of them does not happen
  promises something the person never gets.
<!-- change:welcome-mail-join-step-for-company-addresses -->
- The site sends neither the invitation nor the assistant's message. A colleague
  the team chat lets invite people invites a person who cannot join by
  themselves, on the address of the login, and the company's agent starts the
  conversation. A site that names both while one of them does not happen
  promises something the person never gets.
- The site does not know which mail domain the team chat admits. Where it holds
  one that the team chat does not admit, the mail sends people to a page that
  turns them away.
<!-- /planned-change:welcome-mail-join-step-for-company-addresses -->
- A `welcome_email_template` chosen in a site's System Settings replaces this
  mail, its steps included.

## Use cases

None of its own. Receiving the mail is one step of a person joining the company.

## See Also

- [project/erpnext-ops/spec/domain/site-provisioning](../../domain/site-provisioning.md)
- [project/erpnext-ops/design/architecture/site-blueprint-packaging](../../../design/architecture/site-blueprint-packaging.md)
- [project/erpnext-ops/procedure/customer-onboarding](../../../procedure/customer-onboarding.md)
- [erpnext/procedure/add-a-person](../../../../domain/erpnext/procedure/add-a-person.md)
