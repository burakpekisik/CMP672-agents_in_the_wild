"""In-memory commit graph for fast PR commit ranges (T04 §4).

Loaded once per repository from `git rev-list --topo-order --parents --all`. For every commit it keeps a bit
mask of the refs that contain it, so "which refs contain H" and "is c reachable from an excluded ref" are
integer operations instead of one git call per PR. Exclusion is hereditary (an ancestor of an excluded commit
is excluded), so a PR's own range is a walk from its head that stops at excluded commits.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from agents_in_the_wild.common.git import git


class CommitGraph:
    def __init__(self, order: list[str], parents: dict[str, list[str]], refs: dict[str, str]):
        """order: children-first topological order; parents: commit -> parents; refs: refname -> sha."""
        self.parents = parents
        self.pos = {c: i for i, c in enumerate(order)}
        self.refs = refs
        self.bit = {r: 1 << i for i, r in enumerate(refs)}
        mask: dict[str, int] = {}
        for r, sha in refs.items():
            if sha in parents:
                mask[sha] = mask.get(sha, 0) | self.bit[r]
        for c in order:
            m = mask.get(c, 0)
            if m:
                for p in parents[c]:
                    if p in parents:
                        mask[p] = mask.get(p, 0) | m
        self.mask = mask

    @classmethod
    def from_git(cls, repo: Path, refs: dict[str, str]) -> CommitGraph:
        order, parents = [], {}
        for line in git(["rev-list", "--topo-order", "--parents", "--all"], cwd=repo).splitlines():
            shas = line.split()
            if shas:
                order.append(shas[0])
                parents[shas[0]] = shas[1:]
        return cls(order, parents, refs)

    def mask_of(self, refnames) -> int:
        m = 0
        for r in refnames:
            m |= self.bit.get(r, 0)
        return m

    def containing(self, sha: str) -> set[str]:
        """Refs whose tip has `sha` in its history (including refs pointing at it)."""
        m = self.mask.get(sha, 0)
        return {r for r, b in self.bit.items() if m & b}

    def first_parent_entry(self, fp: list[str]) -> dict[str, int]:
        """For every commit reachable from fp[0]: the largest j such that fp[j] contains it.

        fp is the first-parent chain of a branch, newest first, so fp[j] contains c iff j <= entry[c].
        """
        entry: dict[str, int] = {}
        for j in range(len(fp) - 1, -1, -1):
            stack = [fp[j]]
            while stack:
                c = stack.pop()
                if c in entry or c not in self.parents:
                    continue
                entry[c] = j
                stack.extend(p for p in self.parents[c] if p not in entry)
        return entry

    def walk(self, head: str, excluded: Callable[[str], bool]) -> list[str]:
        """Commits reachable from head that are not excluded, oldest first (parents before children)."""
        if head not in self.parents or excluded(head):
            return []
        seen, stack = {head}, [head]
        while stack:
            c = stack.pop()
            for p in self.parents[c]:
                if p not in seen and p in self.parents and not excluded(p):
                    seen.add(p)
                    stack.append(p)
        return sorted(seen, key=self.pos.__getitem__, reverse=True)
