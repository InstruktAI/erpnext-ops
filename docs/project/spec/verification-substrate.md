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

| Surface | Oracle |
| --- | --- |
| Tenant sites: `apps/site_blueprint/`, the bench image and its Frappe patches in `image/` | A disposable slot running the bench image built from the candidate, driven over https, with a separate read of the sites' databases |
| Applications that work against a tenant site from outside | The same slot. The application runs in the driver container and reaches the site by its own name |
| The operating knowledge and its skill: `docs/domain/erpnext/` | `instrukt docs skills --validate`, and a rendering in a disposable clone, installed with the vendor's plugin command and read for what it holds. No live run |
| The released plugin and its catalog: `plugins/erpnext/`, `.claude-plugin/` | The vendor's validator in `make test`. No live run |
| Project documents | `instrukt docs validate`, `instrukt docs render --check` and independent review. No live run |

### Execution host

`execution_host: ci`, in the workflow `.github/workflows/verify.yml`. The
default runner has the architecture the sites run on. Another Linux runner with
Docker is chosen by its label alone. The same command runs a slot on a computer
with Docker, for building a mission or finding a failure:

```sh
uv run --frozen python -m verification
```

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

<!-- planned-change:refresh-erpnext-stack-image -->
Both images are built from the candidate in every run and tagged with a hash of
the files that define them: the bench image under test from `image/` and
`apps/site_blueprint/`, and the driver image from `verification/Dockerfile.verify`
and the locked Python packages. They stay on the machine that built them,
because publishing them would take a credential and this workflow holds none.
Every other image is pinned by digest.
<!-- change:refresh-erpnext-stack-image -->
Both images are built from the candidate in every run and tagged with a hash of
the files that define them: the bench image under test from the definition its
publisher uses, `image/docker-bake.hcl`, and the driver image from
`verification/Dockerfile.verify` and the locked Python packages. They stay on the
machine that built them, because publishing them would take a credential and
this workflow holds none. An upgrade starts from the published image of the
previous release. That image and every other one is pinned by digest.
<!-- /planned-change:refresh-erpnext-stack-image -->

### Seeding

`verification/seed/` creates two companies, each on its own site, with different
countries, currencies and time zones. It follows
`project/erpnext-ops/procedure/company-site-setup`: the native setup wizard
first, then the settings that let agents connect, then the site blueprint. Each
site gets one person with the `Company Admin` profile. Steps that can report
success without effect are read back. Mail goes to a mailbox inside the slot,
which the driver can read.

### Missions

A mission is the read-only handoff a verifier passes to a dispatch. Its fields
are defined in `verification/mission.py`. It carries:

- a goal, printed with the evidence;
- a driver, the source of a pytest module that acts on the slot from outside. It
  reaches the https origins and the mailbox and has no access to Docker or the
  databases. `verification/docker-compose.verify.yml` lists the addresses and
  logins it receives, and `verification/baseline/driver.py` is a working example;
<!-- planned-change:refresh-erpnext-stack-image -->
- observations, database reads made after the driver has finished, with the rows
  they must return;
- a suite, a selection of the candidate's own integration tests. These reach
  into the bench through Docker, so they count as the candidate's evidence and
  never replace a driver.
<!-- change:refresh-erpnext-stack-image -->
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
<!-- /planned-change:refresh-erpnext-stack-image -->

An independent, code-blind session writes the driver from the goal and the
addresses alone, on the verifier's side. It acts through the dispatch and reads
the transcript in the run log. The runner itself holds no agent, because agent
execution takes a credential.

### Runs and evidence

<!-- planned-change:refresh-erpnext-stack-image -->
- **Pull request:** the checked-in baseline mission at the pull request's head
  commit: one person's first day, and the whole integration suite.
<!-- change:refresh-erpnext-stack-image -->
- **Pull request:** the checked-in missions at the pull request's head commit.
  `baseline` is one person's first day at a fresh company and the whole
  integration suite. `upgrade` is a company at work on the previous release,
  upgraded, and the same suite. A third job compares the image with the one on
  the default branch and fails when it changed without a new release number, or
  when the upgrade does not start from the release it replaces
  (`project/erpnext-ops/procedure/upgrade-bench-image`). Before release `1.0.0`
  the default branch names no numbered release. For that one the job proves that
  the mission's tag and digest belong together, and the reviewer compares the
  tag with the image the default branch publishes.
<!-- /planned-change:refresh-erpnext-stack-image -->
- **Dispatch on the default branch:** that branch's harness against
  `candidate_ref` and `candidate_sha`. The run refuses a commit that is not on
  the named branch. A candidate that changes the harness itself is also dispatched on
  its own branch, as `sdlc/procedure/lifecycle/work/verify` describes for a
  candidate that modifies the verification workflow.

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
<!-- planned-change:refresh-erpnext-stack-image -->
- the Desk in a real browser, and live updates over the websocket, which the
  slot does not run;
<!-- change:refresh-erpnext-stack-image -->
- the Desk in a real browser;
<!-- /planned-change:refresh-erpnext-stack-image -->
- work started by the bench scheduler, which the slot does not run;
- the public route to a site: DNS, ingress and publicly trusted certificates;
- delivery to real mailboxes;
<!-- planned-change:refresh-erpnext-stack-image -->
- the published bench image. A run builds the same sources, and the upstream
  base images it starts from can have changed since publication.
<!-- change:refresh-erpnext-stack-image -->
- the published bench image byte for byte. The publisher builds the same
  definition from the same pinned images and sources, and system packages that
  the build installs can have changed in between.
<!-- /planned-change:refresh-erpnext-stack-image -->

## See Also

- project/erpnext-ops/policy/reliability-checklist
- project/erpnext-ops/design/architecture/site-blueprint-packaging
- sdlc/procedure/verification-bootstrap
