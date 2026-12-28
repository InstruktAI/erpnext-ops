---
description: The one look of every mail a company's ERPNext site sends — the company's name at the top, and what the mail carries under it.
delivered_by: [frame-every-site-mail]
---

# Company Mail — Spec

## What it is

Defines the frame around the mails an ERPNext site sends: notices, approvals,
reminders, documents mailed to customers, and mails about a login. The frame
makes them recognizable as mail from one company. What a mail says is not part
of it.

## Canonical fields

- **One frame.** Every mail has the same font, colours and spacing, whoever
  gets it and whatever part of ERPNext sends it.
- **The company's name at the top.** A site with one company shows that
  company's name. A site with several companies shows the name of the site where
  ERPNext supplies one, and otherwise no name, because the frame does not know
  which company a mail is from. A mail about a login names the site's default
  company on every site, since a login belongs to the site.
- **The company's logo.** Where a site has a brand logo and ERPNext supplies it
  with the mail, it stands above the name.
- **The text is ERPNext's own.** The frame adds, removes and rewords nothing in
  the message.
- **What a mail carries stays.** The heading of a notice, the footer with the
  sender's address and the link to unsubscribe, the print of a document in the
  mail, and attachments all arrive as ERPNext makes them.
- **A wide table stays whole.** A table that does not fit the width of the frame
  makes the frame wider. No column is cut off.

## Known caveats

- ERPNext supplies the site's name with a mail that has a heading, such as a
  notice. That name is `Frappe` until an administrator sets the site's own, and
  it only shows on a site with several companies.
- A mail that ERPNext or a person's own template sends as raw HTML has no frame
  and keeps its own look.
- An email template or an app that brings a complete page of its own is shown
  inside the frame as it is, colours included.

## Use cases

### UC-CM1: A customer gets a document by mail from the company

```gherkin
Scenario: A customer gets a document by mail from the company
  Given a person at the company has a document for a customer
  And their message holds a table with many columns
  When they mail the document to the customer from ERPNext
  Then the mail shows the company's name at the top, in the look of the company's other mails
  And the message reads as the person wrote it, with every column of the table
  And the document is attached
```

## See Also

- [project/erpnext-ops/spec/domain/site-provisioning](../../domain/site-provisioning.md)
- [project/erpnext-ops/spec/feature/site-provisioning/new-person-welcome](new-person-welcome.md)
- [project/erpnext-ops/design/architecture/site-blueprint-packaging](../../../design/architecture/site-blueprint-packaging.md)
