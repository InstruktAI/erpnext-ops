"""Establish which revision a slot is about to run."""

from pathlib import Path

from verification.command import read, succeeds


class SubjectError(RuntimeError):
    """The checked-out tree is not the candidate that was named."""


def identify(subject: Path, candidate_ref: str, candidate_sha: str) -> str:
    """Name the subject's revision, refusing one that is not the named candidate on its own branch."""
    git = ("git", "-C", str(subject))
    head = read(*git, "rev-parse", "HEAD").strip()
    if candidate_sha and head != candidate_sha:
        raise SubjectError(f"the subject is at {head}, not at the candidate {candidate_sha}")
    changed = bool(read(*git, "status", "--porcelain").strip())
    if candidate_sha and changed:
        raise SubjectError("the subject has changes that are not part of the candidate")
    if candidate_ref:
        branch = f"refs/remotes/origin/{candidate_ref.removeprefix('refs/heads/')}"
        if not succeeds(*git, "merge-base", "--is-ancestor", head, branch):
            raise SubjectError(f"{head} is not on {candidate_ref} in this repository")
    return f"{head} with uncommitted changes" if changed else head
