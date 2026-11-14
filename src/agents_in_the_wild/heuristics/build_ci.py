"""Build/CI file patterns (T03 §3.1).

`match_path` returns every pattern a repository-relative path matches. Patterns match on path segments,
anywhere in the tree unless anchored to the root. `extension=True` marks small extensions of the paper's
list (`.yaml` variants, `gradlew`, `mvnw.cmd`) so that reports can count PRs qualifying only through them.
`go.sum` never qualifies.
"""

from __future__ import annotations

from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import PurePosixPath


@dataclass(frozen=True)
class Pattern:
    category: str  # "build" | "ci"
    group: str  # Maven, Gradle, Go, Make, Containers, CI
    kind: str  # basename | under_dir | under_root_dir | path_suffix
    pattern: str
    extension: bool = False


@dataclass(frozen=True)
class Hit:
    path: str
    category: str
    pattern: str
    extension: bool


B, C = "build", "ci"
PATTERNS: tuple[Pattern, ...] = (
    # build – Maven
    Pattern(B, "Maven", "basename", "pom.xml"),
    Pattern(B, "Maven", "under_dir", ".mvn"),
    Pattern(B, "Maven", "basename", "mvnw"),
    Pattern(B, "Maven", "basename", "mvnw.cmd", extension=True),
    # build – Gradle
    Pattern(B, "Gradle", "basename", "*.gradle"),
    Pattern(B, "Gradle", "basename", "*.gradle.kts"),
    Pattern(B, "Gradle", "basename", "gradle.properties"),
    Pattern(B, "Gradle", "under_dir", "gradle/wrapper"),
    Pattern(B, "Gradle", "path_suffix", "gradle/libs.versions.toml"),
    Pattern(B, "Gradle", "basename", "gradlew", extension=True),
    Pattern(B, "Gradle", "basename", "gradlew.bat"),
    # build – Go
    Pattern(B, "Go", "basename", "go.mod"),
    Pattern(B, "Go", "basename", "go.work"),
    Pattern(B, "Go", "basename", ".goreleaser.yml"),
    Pattern(B, "Go", "basename", ".goreleaser.yaml", extension=True),
    # build – Make
    Pattern(B, "Make", "basename", "Makefile"),
    Pattern(B, "Make", "basename", "GNUmakefile"),
    Pattern(B, "Make", "basename", "*.mk"),
    # build – Containers
    Pattern(B, "Containers", "basename", "Dockerfile*"),
    Pattern(B, "Containers", "basename", "*.Dockerfile"),
    Pattern(B, "Containers", "basename", "docker-compose*.yml"),
    Pattern(B, "Containers", "basename", "docker-compose*.yaml", extension=True),
    Pattern(B, "Containers", "basename", "compose*.yml"),
    Pattern(B, "Containers", "basename", "compose*.yaml", extension=True),
    # ci
    Pattern(C, "CI", "under_root_dir", ".github/workflows"),
    Pattern(C, "CI", "under_root_dir", ".github/actions"),
    Pattern(C, "CI", "basename", ".gitlab-ci.yml"),
    Pattern(C, "CI", "basename", "Jenkinsfile"),
    Pattern(C, "CI", "under_dir", ".circleci"),
    Pattern(C, "CI", "basename", ".travis.yml"),
    Pattern(C, "CI", "basename", "azure-pipelines.yml"),
)

NEVER_QUALIFIES = frozenset({"go.sum"})


def _dir_parts(path: PurePosixPath) -> tuple[str, ...]:
    return path.parts[:-1]


def _contains_run(parts: tuple[str, ...], run: tuple[str, ...]) -> bool:
    n = len(run)
    return any(parts[i : i + n] == run for i in range(len(parts) - n + 1))


def _matches(p: Pattern, path: PurePosixPath) -> bool:
    if p.kind == "basename":
        return fnmatchcase(path.name, p.pattern)
    run = tuple(p.pattern.split("/"))
    if p.kind == "under_dir":
        return _contains_run(_dir_parts(path), run)
    if p.kind == "under_root_dir":
        return _dir_parts(path)[: len(run)] == run
    if p.kind == "path_suffix":
        return path.parts[-len(run) :] == run
    raise ValueError(f"unknown pattern kind {p.kind!r}")


def match_path(path: str) -> list[Hit]:
    """All build/CI patterns matched by a repository-relative path (empty list if none)."""
    pp = PurePosixPath(path.strip().lstrip("/"))
    if not pp.parts or pp.name in NEVER_QUALIFIES:
        return []
    return [Hit(path, p.category, p.pattern, p.extension) for p in PATTERNS if _matches(p, pp)]


def classify_path(path: str) -> str | None:
    """`build`, `ci`, `both` (path matches patterns of both categories) or None."""
    cats = {h.category for h in match_path(path)}
    if not cats:
        return None
    return "both" if len(cats) == 2 else cats.pop()


def pattern_rows() -> list[dict]:
    """Rows for reports/pilot/marker_table.csv."""
    return [
        {
            "level": "build_ci",
            "tool": p.group,
            "tool_kind": p.category,
            "field": "path",
            "match_type": p.kind,
            "pattern": p.pattern,
            "extension": p.extension,
            "source": "docs/tasks/pilot/T03_heuristics.md",
        }
        for p in PATTERNS
    ]
