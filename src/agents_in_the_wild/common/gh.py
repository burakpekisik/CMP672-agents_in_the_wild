"""Read-only GitHub API access through the `gh` CLI.

The token is managed by `gh` and never passes through this code. Only queries are sent; nothing on
GitHub is created or modified.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
import threading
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


class RestClient:
    """Rate-limit-aware REST calls through `gh api` (core budget), with retries and backoff.

    The remaining budget is read from `gh api rate_limit` (which does not consume quota) and re-read
    whenever the locally tracked count gets low. Stops with a sleep until reset when fewer than `reserve`
    requests remain. The token never passes through this code.
    """

    def __init__(self, reserve: int = 500, log=print):
        self.reserve = reserve
        self.log = log
        self._lock = threading.Lock()
        self.remaining = 0
        self.reset = 0.0
        self.refresh()

    def refresh(self, retries: int = 10) -> None:
        """Read the core budget; transient gh/network failures (empty or non-JSON output) are retried."""
        for attempt in range(1, retries + 1):
            try:
                proc = subprocess.run(["gh", "api", "rate_limit"], capture_output=True, text=True, timeout=60)
                core = json.loads(proc.stdout)["resources"]["core"]
                self.remaining, self.reset = core["remaining"], float(core["reset"])
                return
            except (subprocess.TimeoutExpired, json.JSONDecodeError, KeyError, TypeError) as exc:
                self.log(f"rate_limit read failed (attempt {attempt}/{retries}): {type(exc).__name__}")
                time.sleep(min(300, 15 * attempt))
        raise GhError("could not read the rate limit")

    def _budget(self) -> None:
        with self._lock:
            self._budget_locked()

    def _budget_locked(self) -> None:
        if self.remaining <= self.reserve + 10:
            self.refresh()
        while self.remaining <= self.reserve:
            seconds = max(0.0, self.reset - time.time()) + 5
            self.log(
                f"core budget low ({self.remaining} left, reserve {self.reserve}); sleeping {seconds:.0f}s"
            )
            time.sleep(seconds)
            self.refresh()
        self.remaining -= 1

    def request(self, args: list[str], out=None, retries: int = 5) -> tuple[int, str]:
        """Run `gh api <args>`. Return (http_status, body); body is empty when `out` (a file object) is given.

        Returns the HTTP status for 4xx answers (404, 410, 451, ...); retries 5xx, rate-limit and
        secondary-limit answers with backoff; raises GhError after the retries are used up.
        """
        for attempt in range(1, retries + 1):
            self._budget()
            try:
                if out is not None:
                    out.seek(0)
                    out.truncate()
                proc = subprocess.run(
                    ["gh", "api", *args],
                    stdout=out if out is not None else subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=out is None,
                    timeout=300,
                )
            except subprocess.TimeoutExpired:
                time.sleep(10 * attempt)
                continue
            err = proc.stderr if isinstance(proc.stderr, str) else proc.stderr.decode("utf-8", "replace")
            if proc.returncode == 0:
                return 200, (proc.stdout if out is None else "")
            match = re.search(r"HTTP (\d{3})", err)
            code = int(match.group(1)) if match else 0
            low = err.lower()
            if code in (403, 429) and (
                "rate limit" in low or "secondary" in low or "abuse" in low or code == 429
            ):
                with self._lock:
                    self.refresh()
                wait = 60 * attempt
                if self.remaining <= self.reserve:
                    wait = max(wait, self.reset - time.time() + 5)
                self.log(f"rate/secondary limit (HTTP {code}); sleeping {wait:.0f}s")
                time.sleep(wait)
                continue
            if code >= 500 or code == 0:
                time.sleep(10 * attempt)
                continue
            return code, err.strip()[:300]
        raise GhError(f"gh api {' '.join(args)[:120]} failed after {retries} attempts")
