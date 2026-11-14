"""Thin wrappers around the git CLI (no credentials, no prompts, no lazy fetching)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

GIT_ENV = {
    **os.environ,
    "GIT_TERMINAL_PROMPT": "0",  # fail instead of prompting for credentials (deleted/private repos)
    "GIT_NO_LAZY_FETCH": "1",  # never fetch missing objects behind our back in partial clones
    "LC_ALL": "C",
}
BASE_ARGS = [
    "-c",
    "core.quotepath=off",
    "-c",
    "diff.renames=false",
    "-c",
    "gc.auto=0",
    "-c",
    "maintenance.auto=0",
]


class GitError(RuntimeError):
    pass


def git(
    args: list[str],
    cwd: Path | None = None,
    input: str | None = None,
    timeout: int | None = None,
    check: bool = True,
) -> str:
    proc = subprocess.run(
        ["git", *BASE_ARGS, *args],
        cwd=cwd,
        input=input,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=GIT_ENV,
        timeout=timeout,
    )
    if check and proc.returncode != 0:
        raise GitError(f"git {' '.join(args[:3])} … exit {proc.returncode}: {proc.stderr.strip()[-400:]}")
    return proc.stdout


def ls_remote(url: str, timeout: int = 300) -> tuple[dict[str, str], str | None]:
    """All refs of a remote ({refname: sha}) and the symbolic target of HEAD (e.g. refs/heads/main)."""
    out = git(["ls-remote", "--symref", url], timeout=timeout)
    refs, head_target = {}, None
    for line in out.splitlines():
        if line.startswith("ref: "):
            target, _, name = line[5:].partition("\t")
            if name == "HEAD":
                head_target = target
            continue
        sha, _, name = line.partition("\t")
        if name:
            refs[name] = sha
    return refs, head_target


def init_partial_bare(path: Path, url: str) -> None:
    """Bare repository whose `origin` is a blob-less promisor remote with no default refspec."""
    path.mkdir(parents=True, exist_ok=True)
    git(["init", "-q", "--bare", str(path)])
    for args in (
        ["remote", "add", "origin", url],
        ["config", "remote.origin.fetch", ""],
        ["config", "remote.origin.promisor", "true"],
        ["config", "remote.origin.partialclonefilter", "blob:none"],
        ["config", "extensions.partialClone", "origin"],
    ):
        git(args, cwd=path)


def is_ancestor(repo: Path, a: str, b: str) -> bool:
    """True if commit a is an ancestor of (or equal to) commit b."""
    proc = subprocess.run(
        ["git", *BASE_ARGS, "merge-base", "--is-ancestor", a, b], cwd=repo, env=GIT_ENV, capture_output=True
    )
    if proc.returncode not in (0, 1):
        raise GitError(f"merge-base --is-ancestor exit {proc.returncode}: {proc.stderr.decode()[-300:]}")
    return proc.returncode == 0
