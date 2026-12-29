# Site Blueprint

Generic Frappe application that provisions uniform `Company Admin` and `Worker` access profiles,
per-DocType custom permission sets, field permission-level Property Setters, automatic `Worker`
Role Profile assignment on staff-linked login creation, and `User.allow_rename = 0` on company
ERPNext sites. It gives every mail a site sends one frame with the company's name at the top. A
site with several companies names none in it, except in mails about a login, which name the
site's default company. It adds a crew and a work site to `Task`, for planning who is expected
where and when. The app also carries the mail that welcomes a new person in their company's
name, and lets the password link in it work for one day. Where a site's `Welcome Mail Settings`
name the company's team chat and its assistant, that mail also says what happens next. Where
they hold the mail domain the team chat admits and the address to join at, a person on that
domain is told to join by themselves.

## Prerequisites

- Frappe v16, ERPNext (`erpnext`) and Frappe HR (`hrms`)

`pyproject.toml` names the exact version of each that the access rules were reviewed against. `bench validate-dependencies` refuses others.

## Usage

Install on a site during initial setup:

```sh
bench --site <site> install-app site_blueprint
```

Re-converge access configuration idempotently on upgrades or maintenance:

```sh
bench --site <site> migrate
```

## Calendar source

The app serves two GET-only endpoints to one kind of caller: a dedicated user whose only role is
`Calendar Publisher Read` and who has a binding in the site's `site_config.json`. Everything else
is refused to that user. A binding without `sources` gives approved absences only.

```json
{
  "calendar_publisher_bindings": {
    "calendar-publisher@example.com": {
      "company": "Example Co",
      "site_fqdn": "erp.example.com",
      "display_name_field": "first_name",
      "absences": true,
      "sources": {
        "closures": {
          "kind": "company_closure",
          "reader_groups": ["everyone@example.com"],
          "select": {"holiday_lists": ["Example 2027"], "closed_on": ["2027-05-05", "2027-12-27"]},
          "details": ["title"],
          "links": false
        }
      }
    }
  }
}
```

The name of a source is free. `kind`, `reader_groups` and the selections of the kind are required;
`details` defaults to none and `links` to `false`. An unknown or missing setting refuses the
source.

| `kind` | `select` | `details` |
|---|---|---|
| `company_closure` | `holiday_lists`: names; `closed_on`: dates, or `"every_listed_date"` | `title` |
| `project_timeline` | `project_types`: names | `title`, `party` |
| `task` | `task_types`: names; `parts`: `work`, `deadline` or both | `title`, `project`; for `work` also `crew`, `work_site` |
| `todo_assignment` | `reference_doctypes`: record types with a company of their own | `assignee`, `reference` |
| `event_appointment` | `event_categories`: names, except `Other`; `unlinked`: `"exclude"`, or `"sole_company"` for events without a company record | `title` |
| `maintenance_visit` | none | `party`, `item`, `assignee` |
| `expected_delivery` | `unconfirmed`: `"skip"`, or `"required_by"` to use the order's own date | `party`, `reference` |
| `receivable`, `payable` | none | `party`, `reference`, `amount` |

`crew` gives the display names of the staff on the task's crew, in the `display_name_field` of the
binding. `work_site` gives the town of the address chosen as the task's work site, and nothing else
of that address. A crew member without that name, or on the staff of another company, refuses the
whole source.

Frappe keeps the site configuration in memory for up to a minute, so a changed or removed grant
takes effect within a minute.

## License

GPL-3.0-or-later
