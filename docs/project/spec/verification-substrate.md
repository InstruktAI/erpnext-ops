---
description: Where and how a change to this repository is verified live — its surfaces, the disposable ERPNext slot, the mission handoff, the evidence a run leaves, and what no run can show.
---

# Verification Substrate — Spec

## Required reads

- sdlc/policy/live-verification

## What it is

This project's fill of the verification substrate that
`sdlc/procedure/lifecycle/work/verify` reads. It says which surfaces the
repository has, how a verifier gets a running one, and how far the evidence
reaches.

## Canonical fields

### Surfaces and their cheapest honest oracle

<!-- planned-change:scope-erpnext-verification -->
| Surface | Oracle |
| --- | --- |
| Tenant sites: `apps/site_blueprint/`, the bench image and its Frappe patches in `image/` | A disposable slot running the bench image built from the candidate, driven over https, with a separate read of the sites' databases |
| Applications that work against a tenant site from outside | The same slot. The application runs in the driver container and reaches the site by its own name |
| The operating knowledge and its skill: `docs/domain/erpnext/` | `instrukt docs skills --validate`, and a rendering in a disposable clone, installed with the vendor's plugin command and read for what it holds. No live run |
| The released plugin and its catalog: `plugins/erpnext/`, `.claude-plugin/` | The vendor's validator in `make test`. No live run |
| Project documents | `instrukt docs validate`, `instrukt docs render --check` and independent review. No live run |
<!-- change:scope-erpnext-verification -->
| Surface | Oracle |
| --- | --- |
| Tenant sites: `apps/site_blueprint/`, the bench image and its Frappe patches in `image/` | A disposable slot running the bench image built from the candidate, driven over https, with a separate read of the sites' databases |
| A client’s interaction with a tenant site | The client runs in the driver container against a disposable site reached by its own name |
| Calendar publisher behavior independent of tenant runtime | Functional checks with synthetic protocol emulators and the installed release check at delivery |
| The operating knowledge and its skill: `docs/domain/erpnext/` | `instrukt docs skills --validate`, and a rendering in a disposable clone, installed with the vendor's plugin command and read for what it holds. No live run |
| The released plugin and its catalog: `plugins/erpnext/`, `.claude-plugin/` | The vendor's validator in `make test`. No live run |
| Project documents | `instrukt docs validate`, `instrukt docs render --check` and independent review. No live run |
<!-- /planned-change:scope-erpnext-verification -->

### Execution host

<!-- planned-change:scope-erpnext-verification -->
`execution_host: ci`, in the workflow `.github/workflows/verify.yml`. The
default runner has the architecture the sites run on. Another Linux runner with
Docker is chosen by its label alone. The same command runs a slot on a computer
with Docker, for building a mission or finding a failure:

```sh
uv run --frozen python -m verification
```
<!-- change:scope-erpnext-verification -->
`execution_host: ci` in `.github/workflows/verify.yml`. Use the sites'
architecture for live checks. A Linux runner with Docker needs only its label.

During development, run `make lint test`. On an idle ARM64 macOS development machine
with the locked dependencies and plugin validator installed, the median of
three consecutive `time make test` runs must stay within 20 seconds. Count the
entire command, including plugin checks and test collection. The publisher's
release test installs one archive into two clean environments. It belongs to
delivery and needs no ERPNext site.

Use a local slot to answer a specific question while building a mission or
reproducing a failure. Pass the focused mission to
`uv run --frozen python -m verification --mission '<json>'`. The unqualified
command runs the complete baseline.
<!-- /planned-change:scope-erpnext-verification -->

### Isolation and concurrency

A slot is one Compose project from `verification/docker-compose.verify.yml`.
Its name is unique to the run. Its networks have no route out and it publishes no
port, so it cannot reach a live system or another slot, and every slot serves
the same https origins. The certificate authority, the passwords and the volumes
exist only for that slot.

On CI each mission has a runner of its own, and at most four run at once. A
computer holds one slot at a time.

The run tears its slot down however the mission ends, and fails if a container,
volume or network is left. After a run that was killed outright, this removes
what it left:

```sh
docker compose -p <slot> down --volumes --remove-orphans
```

### Images

Both images are built from the candidate in every run and tagged with a hash of
the files that define them: the bench image under test from the definition its
publisher uses, `image/docker-bake.hcl`, and the driver image from
`verification/Dockerfile.verify` and the locked Python packages. They stay on the
machine that built them, because publishing them would take a credential and
this workflow holds none. An upgrade starts from the published image of the
previous release. That image and every other one is pinned by digest.

### Seeding

<!-- planned-change:scope-erpnext-verification -->
`verification/seed/` creates two companies, each on its own site, with different
countries, currencies and time zones. It follows
`project/erpnext-ops/procedure/company-site-setup`: the native setup wizard
first, then the settings that let agents connect, then the site blueprint. Each
site gets one person with the `Company Admin` profile. Steps that can report
success without effect are read back. Mail goes to a mailbox inside the slot,
which the driver can read.
<!-- change:scope-erpnext-verification -->
A focused mission can ask for only the first site. Use it when that site
alone can show the outcome. A cross-site claim needs both independent sites.
Missions that omit the choice retain both sites. Upgrades always need both.
Reject a request for observations on a site the mission omits before boot.

`verification/seed/` follows `project/erpnext-ops/procedure/company-site-setup`
on each selected site. The native wizard creates a company before the agent
settings and blueprint are applied. Each company has a person with the
`Company Admin` profile. The two companies differ in country, currency and
time zone. Steps that can report success without effect are read back.
The driver can read mail in the slot's own mailbox.
<!-- /planned-change:scope-erpnext-verification -->

### Missions

A mission is the read-only handoff a verifier passes to a dispatch. Its fields
are defined in `verification/mission.py`. It carries:

- a goal, printed with the evidence;
- a driver, the source of a pytest module that acts on the slot from outside. It
  reaches the https origins and the mailbox and has no access to Docker or the
  databases. `verification/docker-compose.verify.yml` lists the addresses and
  logins it receives, and `verification/baseline/driver.py` is a working example;
- observations, database reads made after the driver has finished, with the rows
  they must return;
- a suite, a selection of the candidate's own integration tests. These reach
  into the bench through Docker, so they count as the candidate's evidence and
  never replace a driver;
- optionally an upgrade: the published image the company starts on, and a second
  driver that puts it to work there. The slot then takes both sites to the
  candidate, returns them to the previous image by restoring their backup, and
  takes them to the candidate again. The mission's driver runs after the return
  and after the last upgrade, so it sees the same records on both releases.

An independent, code-blind session writes the driver from the goal and the
addresses alone, on the verifier's side. It acts through the dispatch and reads
the transcript in the run log. The runner itself holds no agent, because agent
execution takes a credential.

### Runs and evidence

<!-- planned-change:scope-erpnext-verification -->
- **Pull request:** the checked-in missions at the pull request's head commit.
  `baseline` is one person's first day at a fresh company and the whole
  integration suite. `upgrade` is a company at work on the previous release,
  upgraded, and the same suite. A third job compares the image with the one on
  the default branch and fails when it changed without a new release number, or
  when the upgrade does not start from the release it replaces
  (`project/erpnext-ops/procedure/upgrade-bench-image`).
- **Dispatch on the default branch:** that branch's harness against
  `candidate_ref` and `candidate_sha`. The run refuses a commit that is not on
  the named branch. A candidate that changes the harness itself is also dispatched on
  its own branch, as `sdlc/procedure/lifecycle/work/verify` describes for a
  candidate that modifies the verification workflow.
<!-- change:scope-erpnext-verification -->
**Work in progress.** Intermediate todo pull requests get fast checks and
the image release check for image changes. Their eventual integration candidate
carries the delivery checks. A branch name alone is insufficient evidence
that a change can bypass those checks. A work branch leaves them to
integration only while its base branch requires the check `delivery` on
GitHub. Otherwise it runs what its change owes.

**Independent verification.** Dispatch the goal and its observations through
the default branch's harness against `candidate_ref` and `candidate_sha`.
The run refuses a commit outside that branch. Choose the smallest mission
that exercises the changed behavior and the applicable reliability checks.
Include candidate tests only for additional evidence the mission needs.
Apply `sdlc/procedure/lifecycle/work/verify` to changes to the harness itself.

**Delivery.** CI calls `make e2e` for the applicable work on the exact
integration candidate and on direct and dependency pull requests, in
`.github/workflows/delivery.yml`. `tools/delivery.py` says what a changed
path owes, and the run's summary gives the reason for each. The check
`delivery` passes when everything owed has succeeded. The
publisher's release check runs once when its inputs change, outside the
tenant matrix. A change confined to the publisher or its tests starts no
tenant for regression testing. A change to how the publisher talks to a
site still needs independent verification against that site.

A change to the tenant runtime or its integration tests needs the fresh-site
baseline. It checks a person's first day, cross-site isolation, sign-in
discovery and the site integration suite. Changes to the bench
image or blueprint also need the same suite on upgraded sites, including
the access matrix. The upgrade exercises backup, restore and migration
from the release being replaced. The release check guards the version
and starting image (`project/erpnext-ops/procedure/upgrade-bench-image`).
Changes to the verification workflow or shared harness exercise both
missions. Mixed changes take the union of checks. Uncertain scope runs all
checks. A skipped work-branch job cannot supply a delivery result, even
on the same commit: a work branch that left its checks to integration
reports under another name. A pull request from a fork runs none of them
and fails `delivery`.
<!-- /planned-change:scope-erpnext-verification -->

The public run log is the raw evidence. That holds while the workflow's token
only reads the repository, the workflow uses no secret, and all data is
synthetic. A change that breaks one of these needs private evidence storage
first.

### Credentials

None. No sandbox account and no secret belongs to this substrate. An external
service that an application needs is emulated inside the slot.

## Known caveats

These are blind spots. A run cannot show:

- a live company's site, its data, customizations and size;
- how Google Calendar or another vendor's desktop and mobile clients render and
  propagate what an application publishes;
- the Desk in a real browser;
- work started by the bench scheduler, which the slot does not run;
- the public route to a site: DNS, ingress and publicly trusted certificates;
- delivery to real mailboxes;
- the published bench image byte for byte. The publisher builds the same
  definition from the same pinned images and sources, and system packages that
  the build installs can have changed in between.

## See Also

- project/erpnext-ops/policy/reliability-checklist
- project/erpnext-ops/design/architecture/site-blueprint-packaging
- sdlc/procedure/verification-bootstrap
