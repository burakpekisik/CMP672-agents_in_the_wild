"""T02: repository selection from the sampling frame (GitHub GraphQL, metadata only).

Usage: python -m agents_in_the_wild.pilot.select_repos [--limit-batches N]   (or: make pilot-select)

Outputs
  data/pilot/raw/repo_meta/batch_XXXX.json   cached raw responses (ignored by git; reruns reuse them)
  data/pilot/raw/repos_metadata.csv          one row per listed URL
  data/pilot/processed/java_go_repos.csv     selected repositories
  data/pilot/processed/pilot_order.csv       selected repositories shuffled with the study seed
  data/pilot/processed/funnel.json           counts after each filter
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import random
import re
import time

import pandas as pd

from agents_in_the_wild import config
from agents_in_the_wild.common.gh import GhError, graphql, wait_for_rate_limit

BATCH_SIZE = 50
MAX_RETRIES = 3
META_DIR = config.PILOT_RAW / "repo_meta"

REPO_FIELDS = """
  nameWithOwner isFork isArchived isPrivate stargazerCount
  primaryLanguage { name } defaultBranchRef { name } createdAt pushedAt diskUsage
  pom: object(expression: "HEAD:pom.xml") { id }
  gradle: object(expression: "HEAD:build.gradle") { id }
  gradleKts: object(expression: "HEAD:build.gradle.kts") { id }
  gomod: object(expression: "HEAD:go.mod") { id }
"""

_URL_RE = re.compile(r"^https?://(?:www\.)?github\.com/([^/\s]+)/([^/\s]+?)(?:\.git)?/*$", re.IGNORECASE)


def parse_url(url: str) -> tuple[str, str] | None:
    m = _URL_RE.match((url or "").strip())
    return (m.group(1), m.group(2)) if m else None


# --- querying -------------------------------------------------------------------
def build_query(repos: list[tuple[str, str]]) -> str:
    parts = [
        f"r{i}: repository(owner: {json.dumps(o)}, name: {json.dumps(n)}) {{{REPO_FIELDS}}}"
        for i, (o, n) in enumerate(repos)
    ]
    return "query {\n" + "\n".join(parts) + "\nrateLimit { remaining resetAt cost }\n}"


def query_with_retry(repos: list[tuple[str, str]], log) -> dict:
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            body = graphql(build_query(repos))
            # a response without data for any alias (e.g. server timeout) is retried
            if body.get("data") is not None:
                return body
            log(f"  attempt {attempt}: no data ({str(body.get('errors'))[:200]})")
        except (GhError, OSError) as exc:  # subprocess timeouts are OSError subclasses
            log(f"  attempt {attempt}: {exc}")
        time.sleep(5 * attempt)
    raise GhError("batch failed after retries")


def fetch_batch(idx: int, repos: list[tuple[str, str]], log) -> dict:
    """Return the cached batch result, querying GitHub when it is missing.

    Cache format: {"keys": [...], "fetched_at": iso, "results": {key: repo-or-null}, "errors": {key: type}}
    If the whole batch fails, each repository is queried alone, so failures stay per repository.
    """
    path = META_DIR / f"batch_{idx:04d}.json"
    keys = [f"{o}/{n}".lower() for o, n in repos]
    if path.exists():
        cached = json.loads(path.read_text(encoding="utf-8"))
        if cached.get("keys") == keys:
            return cached
        log(f"batch {idx}: cached keys differ, re-querying")

    results: dict[str, dict | None] = {}
    errors: dict[str, str] = {}
    rate = None
    try:
        body = query_with_retry(repos, log)
        rate = (body.get("data") or {}).get("rateLimit")
        _collect(body, keys, list(range(len(repos))), results, errors)
    except GhError:
        log(f"batch {idx}: falling back to single-repository queries")
        for i, repo in enumerate(repos):
            try:
                body = query_with_retry([repo], log)
                rate = (body.get("data") or {}).get("rateLimit") or rate
                _collect(body, [keys[i]], [0], results, errors)
            except GhError as exc:
                results[keys[i]] = None
                errors[keys[i]] = f"QUERY_FAILED: {exc}"

    record = {
        "keys": keys,
        "fetched_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "results": results,
        "errors": errors,
        "rate_limit": rate,
    }
    META_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=1), encoding="utf-8")
    wait_for_rate_limit(rate, log=log)
    return record


def _collect(body: dict, keys: list[str], aliases: list[int], results: dict, errors: dict) -> None:
    data = body.get("data") or {}
    err_by_alias = {}
    for e in body.get("errors") or []:
        path = e.get("path") or []
        if path:
            err_by_alias.setdefault(path[0], e.get("type") or e.get("message", "ERROR")[:80])
    for key, a in zip(keys, aliases, strict=True):
        alias = f"r{a}"
        results[key] = data.get(alias)
        if results[key] is None:
            errors[key] = err_by_alias.get(alias, "NULL_RESULT")


# --- assembling -------------------------------------------------------------------
def load_frame() -> pd.DataFrame:
    with open(config.SAMPLING_FRAME_CSV, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    df = pd.DataFrame(rows)
    parsed = df["github_url"].map(parse_url)
    df["listed_owner"] = parsed.map(lambda p: p[0] if p else None)
    df["listed_name"] = parsed.map(lambda p: p[1] if p else None)
    df["key"] = [
        f"{o}/{n}".lower() if o else None for o, n in zip(df.listed_owner, df.listed_name, strict=True)
    ]
    df["listed_duplicate"] = df["key"].notna() & df["key"].duplicated(keep="first")
    return df


def build_metadata(df: pd.DataFrame, results: dict, errors: dict) -> pd.DataFrame:
    def fields(key):
        r = results.get(key) if key else None
        if not r:
            return {}
        return {
            "name_with_owner": r["nameWithOwner"],
            "is_fork": r["isFork"],
            "is_archived": r["isArchived"],
            "is_private": r["isPrivate"],
            "stars": r["stargazerCount"],
            "primary_language": (r.get("primaryLanguage") or {}).get("name"),
            "default_branch": (r.get("defaultBranchRef") or {}).get("name"),
            "created_at": r["createdAt"],
            "pushed_at": r["pushedAt"],
            "disk_usage_kb": r["diskUsage"],
            "has_pom": r.get("pom") is not None,
            "has_build_gradle": r.get("gradle") is not None,
            "has_build_gradle_kts": r.get("gradleKts") is not None,
            "has_go_mod": r.get("gomod") is not None,
        }

    meta = pd.DataFrame([fields(k) for k in df["key"]], index=df.index)
    out = pd.concat([df, meta], axis=1)
    for c in ("stars", "disk_usage_kb"):
        out[c] = out[c].astype("Int64")
    out["status"] = [
        "invalid_url" if k is None else ("ok" if results.get(k) else "unreachable") for k in out["key"]
    ]
    out["error_type"] = [errors.get(k) if k else "INVALID_URL" for k in out["key"]]
    out["renamed"] = (out["status"] == "ok") & (out["name_with_owner"].str.lower() != out["key"])
    # several listed names can resolve to one repository after a rename: keep the first in list order
    resolved = out["name_with_owner"].str.lower()
    ok_unique = (out["status"] == "ok") & ~out["listed_duplicate"]
    out["resolved_duplicate"] = ok_unique & resolved.duplicated(keep="first") & resolved.notna()
    cols = [
        "github_url",
        "listed_owner",
        "listed_name",
        "key",
        "listed_duplicate",
        "status",
        "error_type",
        "renamed",
        "resolved_duplicate",
        "name_with_owner",
        "is_fork",
        "is_archived",
        "is_private",
        "stars",
        "primary_language",
        "default_branch",
        "created_at",
        "pushed_at",
        "disk_usage_kb",
        "has_pom",
        "has_build_gradle",
        "has_build_gradle_kts",
        "has_go_mod",
        "file_heuristics",
        "git_ignore_file_heuristics",
        "commit_pr_heuristtics",
    ]
    return out[cols]


def select(meta: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    langs = set(config.LANGUAGES)
    f = {"listed": len(meta)}
    cur = meta[meta["key"].notna() & ~meta["listed_duplicate"]]
    f["unique"] = len(cur)
    cur = cur[(cur["status"] == "ok") & ~cur["resolved_duplicate"]]
    f["reachable"] = len(cur)
    f["renamed"] = int(cur["renamed"].sum())  # informational, not a filter
    cur = cur[cur["primary_language"].isin(langs)]
    f["java_or_go"] = len(cur)
    cur = cur[~cur["is_fork"].astype(bool)]
    f["not_fork"] = len(cur)
    cur = cur[~cur["is_archived"].astype(bool)]
    f["not_archived"] = len(cur)
    cur = cur[cur["stars"] >= config.MIN_STARS]
    f["stars_ge_10"] = len(cur)
    f["java_go_selected"] = len(cur)
    f["selected_java"] = int((cur["primary_language"] == "Java").sum())
    f["selected_go"] = int((cur["primary_language"] == "Go").sum())
    root_build = cur[["has_pom", "has_build_gradle", "has_build_gradle_kts", "has_go_mod"]].astype(bool)
    f["selected_without_root_build_file"] = int((~root_build.any(axis=1)).sum())
    return cur, f


def pilot_order(selected: pd.DataFrame) -> pd.DataFrame:
    """Shuffle with the study seed; input sorted by name first so the order does not depend on the CSV."""
    sel = selected.sort_values("name_with_owner", key=lambda s: s.str.lower()).reset_index(drop=True)
    idx = list(range(len(sel)))
    random.Random(config.SEED).shuffle(idx)
    sel = sel.iloc[idx].reset_index(drop=True)
    owner_name = sel["name_with_owner"].str.split("/", n=1, expand=True)
    return pd.DataFrame(
        {
            "rank": range(1, len(sel) + 1),
            "owner": owner_name[0],
            "name": owner_name[1],
            "default_branch": sel["default_branch"],
            "primary_language": sel["primary_language"],
            "stars": sel["stars"],
        }
    )


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--limit-batches", type=int, default=None, help="query only the first N batches (test)")
    args = ap.parse_args()

    def log(msg):
        print(msg, flush=True)

    df = load_frame()
    unique = df[df["key"].notna() & ~df["listed_duplicate"]]
    repos = list(zip(unique["listed_owner"], unique["listed_name"], strict=True))
    batches = [repos[i : i + BATCH_SIZE] for i in range(0, len(repos), BATCH_SIZE)]
    if args.limit_batches is not None:
        batches = batches[: args.limit_batches]
    log(
        f"listed {len(df)}, unique {len(repos)}, invalid URLs {int(df['key'].isna().sum())}, "
        f"listed duplicates {int(df['listed_duplicate'].sum())}; {len(batches)} batches"
    )

    results: dict = {}
    errors: dict = {}
    fetched = []
    for i, batch in enumerate(batches):
        rec = fetch_batch(i, batch, log)
        results.update(rec["results"])
        errors.update(rec["errors"])
        fetched.append(rec["fetched_at"])
        if i % 20 == 0 or i == len(batches) - 1:
            rate = rec.get("rate_limit") or {}
            log(f"batch {i + 1}/{len(batches)} done; rate remaining {rate.get('remaining')}")
    if args.limit_batches is not None:
        log("test run: outputs not written")
        return

    meta = build_metadata(df, results, errors)
    selected, funnel = select(meta)
    funnel = {
        **funnel,
        "chain": ["listed", "unique", "reachable", "java_or_go", "not_fork", "not_archived", "stars_ge_10"],
        "metadata_collected_from": min(fetched),
        "metadata_collected_to": max(fetched),
        "listed_duplicates": int(df["listed_duplicate"].sum()),
        "invalid_urls": int(df["key"].isna().sum()),
        "resolved_duplicates": int(meta["resolved_duplicate"].sum()),
        "unreachable_by_error": meta.loc[meta["status"] == "unreachable", "error_type"]
        .value_counts()
        .to_dict(),
    }

    config.PILOT_PROCESSED.mkdir(parents=True, exist_ok=True)
    meta.to_csv(config.PILOT_RAW / "repos_metadata.csv", index=False)
    selected.to_csv(config.PILOT_PROCESSED / "java_go_repos.csv", index=False)
    pilot_order(selected).to_csv(config.PILOT_PROCESSED / "pilot_order.csv", index=False)
    (config.PILOT_PROCESSED / "funnel.json").write_text(json.dumps(funnel, indent=2) + "\n", encoding="utf-8")

    chain = [funnel[k] for k in funnel["chain"]]
    assert all(a >= b for a, b in zip(chain, chain[1:], strict=False)), "funnel is not monotonic"
    assert len(meta) == len(df), "every listed URL must appear exactly once in repos_metadata.csv"
    log("\nFunnel (slide 10: 10,278 -> 1,269):")
    for k in funnel["chain"] + [
        "java_go_selected",
        "selected_java",
        "selected_go",
        "selected_without_root_build_file",
        "renamed",
    ]:
        log(f"  {k:34} {funnel[k]:>7,}")


if __name__ == "__main__":
    main()
