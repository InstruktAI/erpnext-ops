---
visibility: internal
date: 2026-12-28
number: 8
description: Number the bench image as a product of its own, major.minor.patch, published once per number, instead of composing its tag from the versions of the software inside it.
---

# The Bench Image Has Its Own Release Number — ADR

## Context

The bench image combines Frappe, ERPNext, Frappe HR, a base image, container scripts, the
site blueprint and a set of Frappe patches. Each of them changes on its own, and any of them
can be the only change in a release. The deployments that run the image find a newer one by
comparing tags, with a tool that reads everything after the first hyphen of a tag as a
compatibility family and only offers tags of the same family.

A tag that joins the component versions, such as `v16.55.0-hrms16.53.2-blueprint0.2.7-signin1`,
serves neither side. It does not advance when only Frappe or the base image changes, so the
same tag is pushed again with other contents. And because everything after the first hyphen
changes with almost every release, a deployment is never offered a newer one.

Bench itself refuses an installation whose applications declare version ranges that do not
meet. It says nothing about access: a new ERPNext or Frappe HR release that builds and starts
can give every staff login something it did not reach before.

## Decision

The bench image is released under its own `major.minor.patch` number, starting at `1.0.0`. The
number is written in the image's build definition and reviewed with the change it ships. A
major number means the deployment has to change together with the image. A published number is
never pushed again. The versions inside the image travel as labels.

A pull request that changes the image and keeps its number fails. That holds for a dependency
update as well, and the site blueprint declares the exact ERPNext and Frappe HR versions its
access rules were reviewed against, so no update of the image merges on a green build alone:
someone has to carry it through.

## Consequences

- Deployments find every release by themselves, including one that only changes the base image,
  and see from the number whether they have to change something.
- The tag no longer tells which ERPNext a site runs. That takes the labels, or the site itself.
- The move from a composed tag to the first number is made by hand once, because no tool relates
  the two.
- Every dependency update of the image arrives red and costs an agent's work, also when nothing
  in it matters. Frappe's own patches already demand that work for each Frappe release.
- Two changes to the image that are open at the same time claim the same next number. The second
  one to merge has to take another.

## Alternatives Considered

- **Keep the composed tag and add a build counter.** Advances on every change, but the family
  still changes with each component, so deployments stay blind to newer releases.
- **Use the ERPNext version as the tag, with a suffix for our own changes.** Reads well and
  compares well until something other than ERPNext changes: the suffix is the family again.
- **Number releases by date or by build automatically.** Needs no decision, and says nothing
  about whether a deployment has to change. It also lets an update of ERPNext or Frappe HR
  through that nobody has looked at.
- **Let green updates merge and look for access changes on a schedule.** A second mechanism,
  and the image with the wider access is already published when it looks.
