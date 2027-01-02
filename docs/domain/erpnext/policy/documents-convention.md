---
description: The default way a company's customer and project documents are laid out in its document storage and tied to its ERPNext records — the same structure under each top folder that holds job files, a folder per customer and project, named from the record — and when a company's own mapping replaces it.
---

# Documents Convention — Policy

## Rules

### Which mapping applies

<!-- planned-change:field-sites-and-job-history -->
- **A company's own mapping comes first.** Where the company's knowledge holds a document
  mapping, the agent follows that mapping, whole, and this convention does not apply.
<!-- change:field-sites-and-job-history -->
- **A company's own mapping comes first.** Where the company's knowledge holds a document
  mapping — including for a previously configured company — the agent follows that mapping,
  whole, and this convention does not replace or alter it.
<!-- /planned-change:field-sites-and-job-history -->
- **Both outcomes are recorded.** Establishing the mapping is a step of onboarding a
  company. Its result is written into the company's knowledge: its own mapping, or that it
  follows this convention.
- **No record means nobody has looked.** An agent that finds neither establishes the
  mapping with a company admin before it creates the first folder.

### The convention

- **Job files are split by who may see them.** The company's knowledge names its top
  folders and who can open each. Customers and projects are kept under the ones for its
  own people, by default two: `Management` for the people who decide and `Operations` for
  the people who carry out the work. Access is granted on these top folders. A folder the
  company keeps for public files holds no customers or projects.
<!-- planned-change:field-sites-and-job-history -->
- **The same structure sits under each of them.** A folder per customer holding a folder
  per project, and one folder for internal projects that have no customer.
- **A folder is named from its record.** The record's number first, then the customer when
  the project has one, then the place when the company works on location. A part that
  does not exist is left out.
- **The record holds the link.** The customer or project in ERPNext carries the link to
  its folder. Files are found from the record, not by searching the storage.
- **Nothing more is fixed.** Folders inside a project and the names of files are the
  company's to shape.
<!-- change:field-sites-and-job-history -->
- **The same structure sits under each of them, with durable site folders under `Operations`.**
  `Management` holds a folder per customer holding a folder per project, and one folder for
  internal projects that have no customer. Where a company works at physical sites and uses
  this default convention, `Operations` holds a `Sites` folder with one folder per physical
  `Service Site` (outside customer folders so site technical history survives a change of
  customer), alongside folders for non-site projects.
- **A folder is named from its record.** The record's number first, then the site name (for
  a site folder) or the customer when the project has one, then the place when the company
  works on location. A part that does not exist is left out.
- **The record holds private links by audience.** Attach external folders, original working
  files, and exact issued editions to their ERPNext record as native `File` records with
  `is_private = 1` using the storage provider's stable reference — without manual filename
  versioning and without requiring a second binary copy when the company's own document
  storage preserves originals and exact issued editions (uploading exact bytes privately only
  when no external store retains the edition). Technical files attach to `Item` (model
  manuals), `Service Site` (drawings and site records), `Site Equipment` (unit documentation),
  or `Project` (job instructions); commercial files attach only to commercial records
  (`Quotation`, `Sales Order`, `Sales Invoice`, `Purchase Invoice`), never to `Customer`,
  `Service Site`, `Site Equipment`, or `Project`. Files are found from the record, not by
  searching the storage.
- **Nothing more is fixed.** Folders inside a site or project and the names of files are the
  company's to shape.
<!-- /planned-change:field-sites-and-job-history -->

## Rationale

Where access is granted on a folder and reaches what the folder holds, the top of the
structure decides who sees what. A structure that grew without that split has to be
taken apart before anything in it can be shared with one group and kept from another, so
the split is made before the first file is stored, also in a company of one person.

The same structure under each level lets a person and an agent find the other level's
folder for a customer or project by its name alone.

A name that starts with the record's number stays unique and findable when a customer or
a project is renamed, and it ties the folder to one record without a lookup.

A company that already has a working structure keeps it: its people know where things
are, and another layout gives them nothing they asked for. Recording that the convention was
chosen, as well as that a company's own mapping exists, is what tells a later agent that
somebody looked. Without it the absence of a mapping reads as permission to lay the
default over a structure that is already there.

Every further fixed rule is one more thing each agent has to follow and each person can
break, so the convention fixes only what sharing and finding depend on.

## Scope

Every agent that creates, names, finds or shares folders for a company's customers and
projects, in any document storage.

## Enforcement

Reviewers of a company's onboarding look for the recorded outcome.

## Exceptions

A single customer's or project's folder is shared with a party outside the company, such
as that customer, when a company admin asks for it.

## See Also

- [erpnext/principle/business-and-system](../principle/business-and-system.md)
- [erpnext/policy/operating-disciplines](operating-disciplines.md)
