# Site Blueprint

Generic Frappe application that provisions uniform `Company Admin` and `Worker` access profiles,
per-DocType custom permission sets, field permission-level Property Setters, automatic `Worker`
Role Profile assignment on staff-linked login creation, and `User.allow_rename = 0` on company
ERPNext sites. It also carries the mail that welcomes a new person in their company's name, and
lets the password link in it work for one day. Where a site's `Welcome Mail Settings` name the
company's team chat and its assistant, that mail also says what happens next.

## Prerequisites

- Frappe v16 (`v16.56.0`+)
- ERPNext v16 (`erpnext`)
- Frappe HR v16 (`hrms`)

## Usage

Install on a site during initial setup:

```sh
bench --site <site> install-app site_blueprint
```

Re-converge access configuration idempotently on upgrades or maintenance:

```sh
bench --site <site> migrate
```

## License

GPL-3.0-or-later
