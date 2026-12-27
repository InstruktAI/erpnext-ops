---
description: The mail a new person gets from their company's ERPNext site — the link to choose a password, and what happens after it in the company's team chat.
delivered_by: [welcome-mail-next-steps]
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
- **What happens next.** Under the button and the login, the mail tells the
  person in numbered steps that a second email invites them to the team chat,
  that the company's assistant writes to them there, and that they only have to
  reply. It names the app the team chat runs on, because the invitation comes in
  that app's name, and the name people address the assistant by.
- **Each company's own names.** Both names are values of the site, in its
  `Welcome Mail Settings`. A system administrator sets them.
- **Nothing is promised that is not there.** While either name is empty, the
  mail leaves the steps out and is otherwise the same.
- **Fixed text.** The wording is a template, the same on every site and
  translatable like the rest of the site. No agent writes it.

## Known caveats

- The site sends neither the invitation nor the assistant's message. Whoever
  administers the team chat invites the person, on the address of the login
  (`erpnext/procedure/add-a-person`), and the company's agent starts the
  conversation. A site that names both while one of them does not happen
  promises something the person never gets.
- A `welcome_email_template` chosen in a site's System Settings replaces this
  mail, its steps included.

## Use cases

None of its own. Receiving the mail is one step of a person joining the company.

## See Also

- [project/erpnext-ops/spec/domain/site-provisioning](../../domain/site-provisioning.md)
- [project/erpnext-ops/design/architecture/site-blueprint-packaging](../../../design/architecture/site-blueprint-packaging.md)
- [project/erpnext-ops/procedure/customer-onboarding](../../../procedure/customer-onboarding.md)
- [erpnext/procedure/add-a-person](../../../../domain/erpnext/procedure/add-a-person.md)
