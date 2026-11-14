"""Read-only GitHub API access through the `gh` CLI.

The token is managed by `gh` and never passes through this code. Only queries are sent; nothing on
GitHub is created or modified.
"""

from __future__ import annotations

import datetime as dt
import json
import subprocess
import time


class GhError(RuntimeError):
    pass


def graphql(query: str, timeout: int = 120) -> dict:
    """Run a GraphQL query; return the full JSON response (with partial `data` and `errors`, if any).

    `gh` exits non-zero when the response contains errors (e.g. NOT_FOUND for one alias) but still prints the
    JSON body, so the body is parsed regardless of the exit code. Raises GhError when no JSON body came back.
    """
    proc = subprocess.run(
        ["gh", "api", "graphql", "-f", f"query={query}"],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    try:
        body = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise GhError(f"gh exit {proc.returncode}: {proc.stderr.strip()[:300]}") from exc
    if not isinstance(body, dict) or ("data" not in body and "errors" not in body):
        raise GhError(f"unexpected response: {proc.stdout[:300]}")
    return body


def wait_for_rate_limit(rate: dict | None, min_remaining: int = 100, log=print) -> None:
    """Sleep until the reset time when the remaining GraphQL budget is low."""
    if not rate or rate.get("remaining") is None or rate["remaining"] >= min_remaining:
        return
    reset = dt.datetime.fromisoformat(rate["resetAt"].replace("Z", "+00:00"))
    seconds = max(0.0, (reset - dt.datetime.now(dt.UTC)).total_seconds()) + 5
    log(f"rate limit low ({rate['remaining']} left), sleeping {seconds:.0f}s until {rate['resetAt']}")
    time.sleep(seconds)
