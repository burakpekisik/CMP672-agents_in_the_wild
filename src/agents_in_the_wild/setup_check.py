"""T01: check prerequisites, verify the pinned sampling frame, write reports/environment.txt.

Usage: python -m agents_in_the_wild.setup_check  (or: make check)
Exits with status 1 and a clear message if a prerequisite is missing.
The GitHub token is never printed: `gh auth status` output is discarded, only its exit code is used.
"""

from __future__ import annotations

import csv
import datetime as dt
import platform
import re
import shutil
import subprocess
import sys

from agents_in_the_wild import config


def _run(cmd: list[str], cwd=None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)


def git_version() -> tuple[str, tuple[int, int] | None]:
    out = _run(["git", "--version"]).stdout.strip()
    m = re.search(r"(\d+)\.(\d+)", out)
    return out, (int(m.group(1)), int(m.group(2))) if m else None


def gh_status() -> tuple[str | None, bool]:
    """Return (gh version line or None if not installed, authenticated?)."""
    if shutil.which("gh") is None:
        return None, False
    version = _run(["gh", "--version"]).stdout.splitlines()[0].strip()
    authed = _run(["gh", "auth", "status"]).returncode == 0  # output discarded on purpose
    return version, authed


def free_disk_gb() -> float:
    return shutil.disk_usage(config.ROOT).free / 1e9


def agent_mining_head() -> str | None:
    if not (config.AGENT_MINING_DIR / ".git").exists():
        return None
    return _run(["git", "rev-parse", "HEAD"], cwd=config.AGENT_MINING_DIR).stdout.strip()


def frame_row_count() -> int:
    with open(config.SAMPLING_FRAME_CSV, newline="", encoding="utf-8") as fh:
        return sum(1 for _ in csv.DictReader(fh))


def main() -> int:
    problems: list[str] = []

    git_line, git_ver = git_version()
    if git_ver is None or git_ver < config.MIN_GIT_VERSION:
        problems.append(f"git >= {'.'.join(map(str, config.MIN_GIT_VERSION))} required, found: {git_line!r}")

    gh_line, gh_authed = gh_status()
    if gh_line is None:
        problems.append(
            "gh (GitHub CLI) is not installed. Install it and run `gh auth login` once "
            "(read-only scopes are enough)."
        )
    elif not gh_authed:
        problems.append("gh is installed but not authenticated. Run `gh auth login` once.")

    disk = free_disk_gb()
    if disk < config.MIN_FREE_DISK_GB:
        problems.append(f"free disk space {disk:.1f} GB < {config.MIN_FREE_DISK_GB} GB")

    head = agent_mining_head()
    if head is None:
        problems.append(f"agent-mining clone missing at {config.AGENT_MINING_DIR}")
    elif not head.startswith(config.AGENT_MINING_COMMIT):
        problems.append(f"agent-mining is at {head}, expected {config.AGENT_MINING_COMMIT}")

    rows = None
    if config.SAMPLING_FRAME_CSV.exists():
        rows = frame_row_count()
        print(f"projects_with_agent_traces.csv data rows: {rows:,}")
        if rows != config.EXPECTED_FRAME_ROWS:
            problems.append(f"sampling frame has {rows} rows, expected {config.EXPECTED_FRAME_ROWS}")
    else:
        problems.append(f"missing {config.SAMPLING_FRAME_CSV}")

    for p in [config.HEURISTICS_JSON_DIR] + [
        config.PATTERNS_DIR / f for f in ("bots.csv", "branches.csv", "labels.csv")
    ]:
        if not p.exists():
            problems.append(f"missing {p.relative_to(config.ROOT)}")

    py_line = f"Python {platform.python_version()} ({platform.python_implementation()})"
    env = [
        f"run_date_utc: {dt.datetime.now(dt.UTC).isoformat(timespec='seconds')}",
        f"os: {platform.platform()}",
        f"python: {py_line}",
        f"git: {git_line}",
        f"gh: {gh_line or 'NOT AVAILABLE (gh not installed)'}",
        f"gh_authenticated: {gh_authed}",
        f"agent_mining_url: {config.AGENT_MINING_URL}",
        f"agent_mining_commit: {head or 'NOT AVAILABLE'}",
        f"sampling_frame_rows: {rows if rows is not None else 'NOT AVAILABLE'}",
        f"free_disk_gb_at_check: {disk:.0f}",
        f"seed: {config.SEED}",
    ]
    config.REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    (config.REPORTS_DIR / "environment.txt").write_text("\n".join(env) + "\n", encoding="utf-8")
    print("\n".join(env))

    if problems:
        print("\nPREREQUISITES MISSING:", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1
    print("\nAll prerequisites satisfied.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
