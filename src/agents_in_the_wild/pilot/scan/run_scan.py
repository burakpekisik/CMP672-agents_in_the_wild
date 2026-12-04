"""T04 driver: scan the first PILOT_N repositories of pilot_order.csv in parallel, resumably.

Usage: python -m agents_in_the_wild.pilot.scan.run_scan [--max-rank N]   (or: make pilot-scan)

Each repository runs in its own subprocess (scan_repo.py) with a timeout of REPO_TIMEOUT_MIN; repositories
with a `.done` marker are skipped. data/pilot/raw/scan_log.csv is rebuilt from the per-repository status files
after every run, so it has one row per attempted repository.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import pandas as pd

from agents_in_the_wild import config
from agents_in_the_wild.pilot.scan.scan_repo import CLONE_DIR, SCAN_DIR, repo_slug

SCAN_LOG = config.STAGE_RAW / "scan_log.csv"
ORDER_CSV = config.PILOT_PROCESSED / "pilot_order.csv"  # shared by all stages
LOG_COLUMNS = ["rank", "repo", "status", "pr_refs", "prs_in_scope", "seconds", "error"]


def scan_one(row) -> dict:
    slug = repo_slug(row.owner, row.name)
    cmd = [
        sys.executable,
        "-m",
        "agents_in_the_wild.pilot.scan.scan_repo",
        "--rank",
        str(row.rank),
        "--owner",
        row.owner,
        "--name",
        row.name,
    ]
    if isinstance(row.default_branch, str):
        cmd += ["--default-branch", row.default_branch]
    t0 = time.time()
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True
    )
    try:
        out, err = proc.communicate(timeout=config.REPO_TIMEOUT_MIN * 60)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)  # kill the scanner and its git children
        proc.communicate()
        shutil.rmtree(CLONE_DIR / slug, ignore_errors=True)
        status = {
            "rank": int(row.rank),
            "repo": f"{row.owner}/{row.name}",
            "status": "timeout",
            "error": f"exceeded {config.REPO_TIMEOUT_MIN} min",
            "seconds": round(time.time() - t0, 1),
            "scanned_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        }
        _write_status(slug, status)
        return status
    status_file = SCAN_DIR / f"{slug}.status.json"
    if proc.returncode != 0 or not status_file.exists():
        status = {
            "rank": int(row.rank),
            "repo": f"{row.owner}/{row.name}",
            "status": "error",
            "error": (err or out).strip()[-500:],
            "seconds": round(time.time() - t0, 1),
            "scanned_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        }
        shutil.rmtree(CLONE_DIR / slug, ignore_errors=True)
        _write_status(slug, status)
        return status
    return json.loads(status_file.read_text(encoding="utf-8"))


def _write_status(slug: str, status: dict) -> None:
    SCAN_DIR.mkdir(parents=True, exist_ok=True)
    (SCAN_DIR / f"{slug}.status.json").write_text(json.dumps(status, indent=1), encoding="utf-8")
    (SCAN_DIR / f"{slug}.done").write_text(status["status"] + "\n", encoding="utf-8")


def rebuild_scan_log(order: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for r in order.itertuples():
        f = SCAN_DIR / f"{repo_slug(r.owner, r.name)}.status.json"
        if f.exists():
            st = json.loads(f.read_text(encoding="utf-8"))
            rows.append({c: st.get(c) for c in LOG_COLUMNS})
    log = pd.DataFrame(rows, columns=LOG_COLUMNS).sort_values("rank")
    log.to_csv(SCAN_LOG, index=False)
    return log


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-rank", type=int, default=config.SCAN_RANK_MAX)
    ap.add_argument("--retry-failed", action="store_true", help="rescan repositories whose status is not ok")
    args = ap.parse_args()

    order = pd.read_csv(ORDER_CSV)
    todo_all = order[order["rank"] <= min(args.max_rank, config.SCAN_RANK_MAX)]
    todo = []
    for r in todo_all.itertuples():
        done = SCAN_DIR / f"{repo_slug(r.owner, r.name)}.done"
        if done.exists() and not (
            args.retry_failed and done.read_text().strip() not in ("ok", "unreachable")
        ):
            continue
        todo.append(r)
    print(
        f"{len(todo_all)} repositories up to rank {args.max_rank}; {len(todo)} to scan "
        f"with {config.WORKERS} workers",
        flush=True,
    )

    with ThreadPoolExecutor(max_workers=config.WORKERS) as pool:
        futures = {pool.submit(scan_one, r): r for r in todo}
        for i, fut in enumerate(as_completed(futures), 1):
            st = fut.result()
            print(
                f"[{i}/{len(todo)}] rank {st['rank']:>4} {st['repo']:<50} {st['status']:<11} "
                f"prs={st.get('prs_in_scope')} {st.get('seconds')}s {(st.get('error') or '')[:80]}",
                flush=True,
            )
    log = rebuild_scan_log(order[order["rank"] <= config.SCAN_RANK_MAX])
    print(f"\nscan_log.csv: {len(log)} rows; status counts {log['status'].value_counts().to_dict()}")
    leftovers = [p.name for p in CLONE_DIR.iterdir()] if CLONE_DIR.exists() else []
    print(f"clone directories left: {len(leftovers)} {leftovers[:5]}")


if __name__ == "__main__":
    main()
