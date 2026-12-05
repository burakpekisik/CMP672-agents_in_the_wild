"""F1: archive the still-available GitHub Actions logs of failed PR-triggered workflow runs.

Listing  : GET /repos/{o}/{r}/actions/runs per (event, conclusion); split by day when a query exceeds 1,000.
Download : GET /repos/{o}/{r}/actions/runs/{id}/logs (zip), oldest runs first (logs expire after ~90 days).
Resumable: per-repository `.done` markers for listing, existing zips and index rows for downloads.
Usage    : python -m agents_in_the_wild.mining.ci_logs [--measure]
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from agents_in_the_wild import config
from agents_in_the_wild.common.gh import GhError, RestClient

P = config.CI_LOGS
RUNS_DIR = config.MINING_RAW / "ci_runs"
LOGS_DIR = config.MINING_RAW / "ci_logs"
INDEX_CSV = config.MINING_RAW / "ci_logs_index.csv"
LOG_DIR = config.MINING_RAW / "logs"
INDEX_FIELDS = ["repo", "run_id", "created_at", "status", "bytes", "detail"]
RUN_FIELDS = [
    "id",
    "run_attempt",
    "name",
    "path",
    "event",
    "conclusion",
    "created_at",
    "updated_at",
    "head_sha",
    "head_branch",
    "head_repository",
    "pull_requests",
]


def log(msg: str) -> None:
    print(f"{dt.datetime.now(dt.UTC):%Y-%m-%d %H:%M:%S}Z {msg}", flush=True)


def slug(repo: str) -> str:
    return repo.replace("/", "__")


def split_days(start: str, end: str) -> list[str]:
    """Inclusive list of ISO days between two ISO dates."""
    d0, d1 = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
    return [(d0 + dt.timedelta(days=i)).isoformat() for i in range((d1 - d0).days + 1)]


def run_record(run: dict) -> dict:
    head_repo = run.get("head_repository") or {}
    return {
        "id": run["id"],
        "run_attempt": run.get("run_attempt"),
        "name": run.get("name"),
        "path": run.get("path"),
        "event": run.get("event"),
        "conclusion": run.get("conclusion"),
        "created_at": run.get("created_at"),
        "updated_at": run.get("updated_at"),
        "head_sha": run.get("head_sha"),
        "head_branch": run.get("head_branch"),
        "head_repository": head_repo.get("full_name"),
        "pull_requests": [pr.get("number") for pr in run.get("pull_requests") or []],
    }


def wanted(run: dict, start: str, end: str) -> bool:
    """Client-side guard: right event, right conclusion, created inside the window (UTC days, inclusive)."""
    created = (run.get("created_at") or "")[:10]
    return (
        run.get("event") in P["events"]
        and run.get("conclusion") in P["conclusions"]
        and start <= created <= end
    )


def _query(client: RestClient, repo: str, event: str, conclusion: str, created: str, first_only: bool):
    """Return (status, total_count, runs). Pages through all results unless first_only."""
    runs, total, page = [], 0, 1
    while True:
        args = [
            f"/repos/{repo}/actions/runs",
            "--method",
            "GET",
            "-f",
            f"created={created}",
            "-f",
            f"event={event}",
            "-f",
            f"status={conclusion}",
            "-f",
            f"per_page={P['per_page']}",
            "-f",
            f"page={page}",
        ]
        code, body = client.request(args)
        if code != 200:
            return code, 0, []
        data = json.loads(body)
        total = data["total_count"]
        runs += data["workflow_runs"]
        if first_only and total > P["max_results"]:
            return 200, total, []
        if len(data["workflow_runs"]) < P["per_page"] or len(runs) >= min(total, P["max_results"]):
            return 200, total, runs
        page += 1


def list_repo(client: RestClient, repo: str) -> tuple[dict[int, dict], list[str], int | None]:
    """All matching runs of a repository. Returns (runs by id, warnings, http_error)."""
    found: dict[int, dict] = {}
    warnings: list[str] = []
    start, end = P["window_start"], P["window_end"]
    for event in P["events"]:
        for conclusion in P["conclusions"]:
            code, total, runs = _query(client, repo, event, conclusion, f"{start}..{end}", first_only=True)
            if code != 200:
                return found, warnings, code
            if total > P["max_results"]:
                for day in split_days(start, end):
                    code, dtotal, druns = _query(
                        client, repo, event, conclusion, f"{day}..{day}", first_only=False
                    )
                    if code != 200:
                        return found, warnings, code
                    if dtotal > P["max_results"]:
                        warnings.append(
                            f"{event}/{conclusion}/{day}: {dtotal} runs, only {P['max_results']} listed"
                        )
                    runs += druns
            for run in runs:
                if wanted(run, start, end):
                    found[run["id"]] = run_record(run)
    return found, warnings, None


def list_all(client: RestClient, repos: list[str]) -> dict:
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    stats = {"listed": 0, "failed": 0, "runs": 0, "seconds": 0.0}
    for i, repo in enumerate(repos, 1):
        base = RUNS_DIR / slug(repo)
        done, jsonl = base.with_suffix(".done"), base.with_suffix(".jsonl")
        if done.exists():
            continue
        t0 = time.time()
        try:
            runs, warnings, error = list_repo(client, repo)
        except GhError as exc:
            log(f"[{i}/{len(repos)}] {repo}: listing error {exc}")
            continue
        with open(jsonl, "w") as fh:
            for run in runs.values():
                fh.write(json.dumps(run) + "\n")
        done.write_text(json.dumps({"runs": len(runs), "http_error": error, "warnings": warnings}) + "\n")
        stats["seconds"] += time.time() - t0
        stats["failed" if error else "listed"] += 1
        stats["runs"] += len(runs)
        if error or warnings or runs:
            log(f"[{i}/{len(repos)}] {repo}: {len(runs)} runs error={error} warnings={warnings}")
    return stats


def load_index() -> dict[tuple[str, int], dict]:
    if not INDEX_CSV.exists():
        return {}
    with open(INDEX_CSV, newline="") as fh:
        return {(r["repo"], int(r["run_id"])): r for r in csv.DictReader(fh)}


def collect_runs(repos: list[str]) -> list[tuple[str, dict]]:
    """Listed runs of the given repositories, oldest first."""
    out = []
    for repo in repos:
        jsonl = (RUNS_DIR / slug(repo)).with_suffix(".jsonl")
        if jsonl.exists():
            out += [(repo, json.loads(line)) for line in open(jsonl)]
    return sorted(out, key=lambda x: (x[1]["created_at"], x[1]["id"]))


def valid_zip(path: Path) -> bool:
    return path.exists() and path.stat().st_size > 0 and zipfile.is_zipfile(path)


def _fetch(client: RestClient, repo: str, run: dict) -> tuple[str, str, int]:
    """Download one log zip. Returns (status, detail, bytes). Statuses: ok, gone_410, gone_404, error."""
    target = LOGS_DIR / slug(repo) / f"{run['id']}.zip"
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_suffix(".part")
    try:
        with open(part, "w+b") as fh:
            code, detail = client.request([f"/repos/{repo}/actions/runs/{run['id']}/logs"], out=fh)
    except GhError as exc:
        code, detail = 0, str(exc)[:200]
    size = part.stat().st_size if part.exists() else 0
    try:
        if code == 200 and valid_zip(part):
            part.replace(target)
            return "ok", "", size
    finally:
        part.unlink(missing_ok=True)
    if code in (404, 410):
        return f"gone_{code}", detail, 0
    return "error", detail or f"HTTP {code}, invalid zip", 0


PRIORITY_FILE = config.MINING_RAW / "ci_logs_priority.txt"


def prioritise(todo: list, priority_ids: set) -> list:
    """Priority runs first; the oldest-first order is kept inside both groups (stable sort)."""
    return sorted(todo, key=lambda item: item[1]["id"] not in priority_ids)


def apr_run_ids(runs: list[tuple[str, dict]]) -> set:
    """Run ids relevant to RQ2: runs on a commit of an in-scope APR/mixed PR of an eligible repository
    (git-stage data), or runs whose `pull_requests` field names such a PR."""
    import pandas as pd

    pc = pd.read_csv(config.MINING_PROCESSED / "pr_classified.csv.gz", low_memory=False,
                     usecols=["repo", "number", "in_scope", "label"])  # fmt: skip
    eligible = set(pd.read_csv(config.MINING_PROCESSED / "repo_summary.csv").query("eligible")["repo"])
    sel = pc[(pc["in_scope"] == True) & pc["label"].isin(["apr", "mixed"]) & pc["repo"].isin(eligible)]  # noqa: E712
    wanted = {(r.repo, int(r.number)) for r in sel.itertuples()}
    shas: set = set()
    for repo in sel["repo"].unique():
        with open(config.MINING_RAW / "pr_scan" / f"{slug(repo)}.jsonl", encoding="utf-8") as fh:
            for line in fh:
                p = json.loads(line)
                if (repo, p["number"]) in wanted:
                    shas.add(p["head_sha"])
                    shas.update(c["sha"] for c in p["commits"])
    ids = set()
    for repo, run in runs:
        prs = {(repo, int(n)) for n in (run.get("pull_requests") or []) if n is not None}
        if run.get("head_sha") in shas or prs & wanted:
            ids.add(run["id"])
    return ids


def download_all(client: RestClient, repos: list[str]) -> dict:
    index = load_index()
    todo = []
    for repo, run in collect_runs(repos):  # oldest first
        prev = index.get((repo, run["id"]))
        if valid_zip(LOGS_DIR / slug(repo) / f"{run['id']}.zip") or (prev and prev["status"] != "error"):
            continue
        todo.append((repo, run))
    if PRIORITY_FILE.exists():  # RQ2-relevant runs first (written by --write-priority)
        todo = prioritise(todo, {int(x) for x in PRIORITY_FILE.read_text().split()})
    stats = {"ok": 0, "gone_410": 0, "gone_404": 0, "error": 0, "bytes": 0, "seconds": 0.0, "todo": len(todo)}
    new_file = not INDEX_CSV.exists()
    INDEX_CSV.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    with (
        open(INDEX_CSV, "a", newline="") as idx,
        ThreadPoolExecutor(max_workers=P["download_workers"]) as pool,
    ):
        writer = csv.DictWriter(idx, INDEX_FIELDS)
        if new_file:
            writer.writeheader()
        # map() yields in submission order, so the oldest runs are handled first
        for n, ((repo, run), (status, detail, size)) in enumerate(
            zip(todo, pool.map(lambda x: _fetch(client, *x), todo), strict=True), 1
        ):
            stats[status] += 1
            stats["bytes"] += size
            writer.writerow(
                {
                    "repo": repo,
                    "run_id": run["id"],
                    "created_at": run["created_at"],
                    "status": status,
                    "bytes": size,
                    "detail": detail.replace("\n", " "),
                }
            )
            idx.flush()
            if n % 500 == 0 or status == "error":
                log(
                    f"download {n}/{len(todo)} {repo} {run['id']} {status} {detail[:80]} "
                    f"[ok={stats['ok']} 410={stats['gone_410']} 404={stats['gone_404']} err={stats['error']} "
                    f"bytes={stats['bytes']}]"
                )
    stats["seconds"] = time.time() - t0
    return stats


def repo_order() -> list[str]:
    path = config.PILOT_PROCESSED / "pilot_order.csv"
    with open(path, newline="") as fh:
        rows = list(csv.DictReader(fh))
    rows.sort(key=lambda r: int(r["rank"]))
    return [f"{r['owner']}/{r['name']}" for r in rows]


def measure(client: RestClient, repos: list[str]) -> bool:
    """List + download the first repositories, extrapolate; return True when the full run is acceptable."""
    sample, total = repos[: P["measure_repos"]], len(repos)
    t0 = time.time()
    lst = list_all(client, sample)
    n_runs = len(collect_runs(sample))
    dl = download_all(client, sample)
    log(f"measured {len(sample)} repos in {time.time() - t0:.0f}s: runs={n_runs} listing={lst} download={dl}")
    if n_runs == 0:
        log("no runs in the sample: cannot extrapolate; proceeding")
        return True
    index = load_index()
    sizes = [int(r["bytes"]) for k, r in index.items() if k[0] in sample and r["status"] == "ok"]
    mean_bytes = sum(sizes) / len(sizes) if sizes else 0
    scale = total / len(sample)
    est_runs = n_runs * scale
    est_gb = est_runs * mean_bytes / 1e9
    per_req = max(dl["seconds"] / max(dl["todo"], 1), 0.3)
    per_list = lst["seconds"] / max(lst["listed"] + lst["failed"], 1)
    est_hours = (est_runs * max(per_req, 0.3) + total * per_list) / 3600
    log(
        f"runs/repo={n_runs / len(sample):.1f} bytes/log={mean_bytes:.0f} (n={len(sizes)}) "
        f"-> est runs={est_runs:.0f}, disk={est_gb:.1f} GB, time={est_hours:.1f} h (rate-limit floor "
        f"{(est_runs + total * 4) / 4500:.1f} h at 4,500 req/h)"
    )
    return est_gb <= P["max_disk_gb"] and est_hours <= P["max_hours"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--measure", action="store_true", help="measure on the first repositories and stop")
    ap.add_argument("--skip-measure", action="store_true")
    ap.add_argument("--write-priority", action="store_true", help="write the RQ2-relevant run ids and stop")
    args = ap.parse_args()
    if args.write_priority:
        ids = apr_run_ids(collect_runs(repo_order()))
        PRIORITY_FILE.write_text("\n".join(str(i) for i in sorted(ids)) + "\n")
        log(f"wrote {len(ids)} priority run ids to {PRIORITY_FILE}")
        return
    client = RestClient(reserve=P["reserve_requests"], log=log)
    repos = repo_order()
    log(f"{len(repos)} repositories; core budget {client.remaining}")
    if not args.skip_measure:
        ok = measure(client, repos)
        if args.measure:
            return
        if not ok:
            log("extrapolation exceeds the limits: stopping (see config max_disk_gb / max_hours)")
            raise SystemExit(2)
    stats = list_all(client, repos)
    n_failed = sum(1 for r in repos if _http_error(r))
    log(
        f"LISTING COMPLETE: {stats}; repos with HTTP error: {n_failed}; runs total {len(collect_runs(repos))}"
    )
    log(f"DOWNLOAD DONE: {download_all(client, repos)}")


def _http_error(repo: str) -> int | None:
    done = (RUNS_DIR / slug(repo)).with_suffix(".done")
    return json.loads(done.read_text()).get("http_error") if done.exists() else None


if __name__ == "__main__":
    main()
