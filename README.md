# erpnext-ops

How agents run a small company's ERPNext for the people who work there.

People tell their own agent what happened or what they need, in normal words: "the
customer paid", "I worked four hours at the Silva job", "who is late paying us?". agent
does the work in the company's ERPNext, under that person's own login, following the
operating knowledge in this repository.

## What is here

| Path | What it is |
| --- | --- |
| `docs/domain/erpnext/` | The operating knowledge: principles, rules, and procedures for the things a business does. Invoices and payments, credit notes and refunds, overdue debt, period close, work hours, material taken for a job, absence, getting a person started. |
| `docs/project/` | How this project itself works: how ERPNext is set up for a company being onboarded, and which models may do this work. |
| `tools/` | The tasks behind the `make` commands. |
| `plugins/erpnext/` | The last released plugin. Not edited by hand. |
| `apps/site_blueprint/` | The Frappe site blueprint application delivering uniform `Company Admin` and `Worker` access profiles, field permission rules, automatic `Worker` profile assignment on staff-login creation, and login-rename protection. |
| `image/` | The ERPNext image the sites run, with the staff-administration and site blueprint applications added. `image/docker-bake.hcl` holds every version in it. |
| `verification/` | The live check: it builds a disposable ERPNext with two invented companies from this checkout, uses it as a person would, and removes it again. |

## How it fits together

1. **ERPNext serves its own MCP server.** The agent reaches a company's site through it as a
   connector. Each person signs in with their own ERPNext account, so everything they do
   is recorded under their name and limited by their rights.
2. **The documents are the product.** They say how to work in ERPNext safely: search
   before creating, draft before posting, preview the ledger, read back what was stored.
   No tool enforces that sequence; the documents carry it.
3. **The documents render into a skill.** `instrukt docs skills` decides what goes in: the
   domain's `index.yaml` says which documents load at once and which on demand, and a
   document marked `visibility: local` stays on the computer. Nothing else in this
   repository selects documents.
4. **The agent loads it as a skill.** One short description is always in view; the rules load
   when the work is ERP work; each procedure loads when the request calls for it.

## Use the plugin

Ask your agent to follow the instruktions of this repo (`InstruktAI/erpnext-ops`).

The plugin needs a connector to an ERPNext site that serves the MCP server: add the site's
`/api/v2/mcp` address as a custom connector and sign in.

To give it to a whole organization at once, the organization follows a small
private catalog repository that lists this plugin; `docs/project/procedure/customer-onboarding.md`
describes that.

## Work on it

```sh
make install   # the pinned tools
make lint      # lint and type-check the repository Python code
make test      # validate the released plugin and run the functional tests
```

These need no Docker and no ERPNext, and `make lint test` is all that work in progress calls for.

`make e2e` runs the delivery checks: the publisher's installed release, a fresh company on a
disposable ERPNext, and a company upgraded from the previous image release. CI runs the ones a
change owes before it is delivered, and says why in the run's summary. `make e2e CHECK=publisher`
runs one of them; `baseline` and `upgrade` need Docker.

To answer one question about a running ERPNext, pass a small mission to
`uv run --frozen python -m verification --mission '<json>'`. A mission with `"tenants": ["alpha"]`
starts one company instead of two. `docs/project/spec/verification-substrate.md` describes all of it.

After changing the operating knowledge, check it the way publication does:

```sh
instrukt docs validate            # every document and reference
instrukt docs skills --validate   # what the skill would hold, without writing it
```

`skills/` and the catalog's entry are written by CI alone, so a rendering made while
trying something out is not committed.

Publishing the skill and releasing the plugin belong to the shared workflows of
`InstruktAI/workflows`, which this repository does not call yet. Until it does, no new
version can be released. Released versions stay installable at their tags.

The image is released under its own number, `morriz/erpnext-hrms:<major.minor.patch>`, when a
change to it reaches `main`. Its labels name the versions inside and the commit it was built from.
Renovate proposes new versions; `docs/project/procedure/upgrade-bench-image.md` says how one
becomes a release, and `UPGRADING.md` what a deployment has to do for it.

## License

GPL-3.0, see `LICENSE`. The image recipe in `image/` derives from frappe/frappe_docker,
which is MIT licensed; its notice is in `image/LICENSE.frappe_docker`.
