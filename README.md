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
| `skill/` | What goes into the plugin and how: which documents load at once and which on demand. |
| `tools/` | The builder that turns the documents into an agent plugin, and the release tasks. |
| `plugins/erpnext/` | The released plugin, built by CI. Not edited by hand. |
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
3. **CI builds the plugin from the documents.** Every push builds it and runs Anthropic's
   plugin validator. A release builds it at a version, commits it under `plugins/`, tags
   it and publishes it.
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
make test      # build the plugin and validate it
make e2e       # run sandbox integration acceptance tests
```

`uv run --frozen python -m verification` runs the live check on a computer with Docker. A
pull request that changes the site applications, the image, the tests or the check itself
runs it on CI.
`docs/project/spec/verification-substrate.md` describes it.

A release of the plugin is cut by running the `release` workflow with a version such as
`v1.2.3`.

The image is released under its own number, `morriz/erpnext-hrms:<major.minor.patch>`, when a
change to it reaches `main`. Its labels name the versions inside and the commit it was built from.
Renovate proposes new versions; `docs/project/procedure/upgrade-bench-image.md` says how one
becomes a release, and `UPGRADING.md` what a deployment has to do for it.

## License

GPL-3.0, see `LICENSE`. The image recipe in `image/` derives from frappe/frappe_docker,
which is MIT licensed; its notice is in `image/LICENSE.frappe_docker`.
