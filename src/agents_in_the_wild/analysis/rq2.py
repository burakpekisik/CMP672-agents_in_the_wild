"""F6: RQ2 pipeline (reasons for rejecting or revising agent build/CI PRs).

Usage: python -m agents_in_the_wild.analysis.rq2 <step> [flags]; steps (make analysis-rq2-<step>):
  sample      population + frozen stratified sample          -> data/analysis/rq2/rq2_population.csv.gz, rq2_sample.csv
  repair-sample  repair the frozen sample after a population change (decision 8) -> rq2_sample.csv, rq2_assignment.csv,
              rq2_sampling.json (repair block), sample_repair.csv, coding/sheet_changes.csv, llm_batches/batch_08.txt
  recode-list --old-packets DIR   kept PRs whose follow-up / build/CI packet sections changed -> llm_batches/batch_09_recode.txt
  evidence    evidence per sampled PR (cache + index)        -> data/analysis/rq2/evidence/ (git-ignored), rq2_evidence_index.csv
  assign      validation split of the calibration rows       -> rq2_assignment.csv (repo, number, role, validator)
  diffs       build/CI diffs of follow-up commits (REST)     -> data/analysis/rq2/commit_diffs/ (git-ignored)
  packets     one evidence packet per sampled PR (for LLM)   -> data/analysis/rq2/packets/<owner>__<name>__<number>.md
  llm-check   validate the LLM coder's codes                 -> coding/coding_LLM.csv (written by the LLM step, not here)
  sheets      --phase validation|review|human: export + import -> coding/coding_<X>, review_<X>, human_<X> (.csv|.xlsx)
  kappa       human-vs-LLM kappa on the validation rows      -> rq2_kappa.json, rq2_disagreements.csv, rq2_adjudication.csv
  report      final codes, summary, report, Table VI         -> data/analysis/rq2/rq2_final_codes.csv, reports/analysis/rq2_*

Operationalisation (paper, Section III-B6; choices beyond the text are listed in the report):
- Population: APRs of the RQ1 analysis set (closed, in window, non-draft, eligible repositories).
  rejected = closed and not merged.  revised = merged AND (at least one CHANGES_REQUESTED review OR at least one
  follow-up commit that touches a build/CI file after creation).  Merged APRs with neither are not in the RQ2
  population (counted as `merged_clean`).
- Sample: Cochran n0 = z^2 p (1-p) / e^2 with finite-population correction n = n0 / (1 + (n0 - 1) / N), rounded up;
  all PRs when N <= n.  Proportional allocation by agent (largest remainder, at least one per non-empty
  stratum), then by outcome type within an agent when the agent's allocation can cover every outcome present
  (otherwise the agent is sampled as one stratum).  Seed 672 inside every stratum.
- Coding (decision 5, 2026-12-05; Ahmed, Devanbu, Treude, Pradel, MSR 2025, DOI 10.1109/MSR66628.2025.00086):
  an LLM coder codes every sampled PR from its evidence packet. The seeded 20% calibration subset is the validation
  set: it is split disjointly among the three human coders (seeded shuffle, round-robin), who code blind. Kappa
  (human vs LLM, primary code) must reach kappa_min. Validation disagreements are adjudicated by a different human
  (rotation A->B, B->C, C->A). When review_llm_only is enabled, humans review the other low-confidence PRs and a
  seeded spot-check of spot_check_share of the rest. Final code precedence: adjudicated > validation agreed >
  review override > review agree > LLM accepted.
"""

# ruff: noqa: E501
from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import re
import subprocess
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd
from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from agents_in_the_wild import config
from agents_in_the_wild.analysis import rq1
from agents_in_the_wild.common import merge_commits
from agents_in_the_wild.common.gh import GhError, RestClient, graphql
from agents_in_the_wild.heuristics.build_ci import match_path
from agents_in_the_wild.mining import api_flatten

CFG = config.ANALYSIS["rq2"]
IN = config.MINING_PROCESSED / "api_prs.csv.gz"
API_DIR = config.MINING_RAW / "api"
CI_RUNS = config.MINING_RAW / "ci_runs"
CI_LOGS = config.MINING_RAW / "ci_logs"
CI_INDEX = config.MINING_RAW / "ci_logs_index.csv"
D = config.ANALYSIS_PROCESSED.parent / "rq2"
R = config.ANALYSIS_REPORTS
NA = "NOT AVAILABLE"

# --- codebook (Table III, seeded with DevOps-Gym) --------------------------------------------------------
DEVOPS_GYM = ("toolchain_environment", "multi_step_planning", "domain_knowledge")
FIELD_ONLY = (
    "abandoned_no_review",
    "duplicate_alternative",
    "unwanted_reviewer_misalignment",
    "project_policy",
)
NO_EVIDENCE = "no_evidence"
CODES = (*DEVOPS_GYM, *FIELD_ONLY, NO_EVIDENCE)
BUILD_ERROR_TYPES = (
    "dependency_version_conflict",
    "build_misconfiguration",
    "compilation_error",
    "toolchain_mismatch",
    "unavailable_dependency_resource",
)
CODE_LABELS = {
    "toolchain_environment": "Toolchain \\& environment",
    "multi_step_planning": "Multi-step planning",
    "domain_knowledge": "Domain knowledge gaps",
    "abandoned_no_review": "Abandoned (no review)",
    "duplicate_alternative": "Duplicate / alternative used",
    "unwanted_reviewer_misalignment": "Unwanted / reviewer mismatch",
    "project_policy": "Project policy",
}
OUTCOMES = ("rejected", "revised")
BOT_LOGINS = {"copilot", "github-actions", "coderabbitai", "codecov", "copilot-pull-request-reviewer"}


def category(code: str) -> str:
    if code in DEVOPS_GYM:
        return "devops_gym"
    if code in FIELD_ONLY:
        return "field_only"
    return "no_evidence" if code == NO_EVIDENCE else "inductive"


# --- statistics ------------------------------------------------------------------------------------------
def cochran_n(population: int, z: float | None = None, p: float | None = None, e: float | None = None) -> int:
    """Cochran sample size with finite-population correction, rounded up; the whole population if smaller."""
    z, p, e = z or CFG["z"], p or CFG["p"], e or CFG["margin"]
    n0 = z * z * p * (1 - p) / (e * e)
    n = math.ceil(n0 / (1 + (n0 - 1) / population)) if population else 0
    return min(n, population)


def allocate(sizes: dict[str, int], n: int) -> dict[str, int]:
    """Proportional allocation of n draws by largest remainder, at least 1 per non-empty stratum, at most the
    stratum size. If n is smaller than the number of strata the largest strata get one each."""
    keys = [k for k, v in sizes.items() if v > 0]
    total = sum(sizes[k] for k in keys)
    n = min(n, total)
    if n <= len(keys):
        top = sorted(keys, key=lambda k: (-sizes[k], k))[:n]
        return {k: (1 if k in top else 0) for k in sizes}
    quota = {k: n * sizes[k] / total for k in keys}
    out = {k: min(sizes[k], max(1, math.floor(quota[k]))) for k in keys}
    while sum(out.values()) < n:  # add by largest remainder among strata with room
        room = [k for k in keys if out[k] < sizes[k]]
        k = max(room, key=lambda k: (quota[k] - out[k], sizes[k], k))
        out[k] += 1
    while sum(out.values()) > n:  # the >=1 floor overshot: take from the most over-allocated stratum
        over = [k for k in keys if out[k] > 1]
        k = max(over, key=lambda k: (out[k] - quota[k], k))
        out[k] -= 1
    return {k: out.get(k, 0) for k in sizes}


def cohen_kappa(a: list, b: list) -> float | None:
    """Cohen's kappa for two raters on nominal labels; None when undefined (no items, or both constant-equal
    expected agreement of 1 with observed agreement below 1)."""
    if len(a) != len(b):
        raise ValueError("rating lists differ in length")
    n = len(a)
    if n == 0:
        return None
    po = sum(x == y for x, y in zip(a, b, strict=True)) / n
    ca, cb = Counter(a), Counter(b)
    pe = sum(ca[k] * cb.get(k, 0) for k in ca) / (n * n)
    if pe == 1:
        return 1.0 if po == 1 else None
    return (po - pe) / (1 - pe)


# --- population and sample ------------------------------------------------------------------------------------
def changes_requested_counts(rows: pd.DataFrame) -> pd.Series:
    """Number of CHANGES_REQUESTED reviews per PR. Column `changes_requested_reviews` when the flattened data
    has it, otherwise read from the raw GraphQL records of the PRs concerned."""
    if "changes_requested_reviews" in rows.columns:
        return rows["changes_requested_reviews"].fillna(0).astype(int)
    out = {}
    for repo, grp in rows.groupby("repo"):
        f = API_DIR / f"{repo.replace('/', '__')}.jsonl"
        wanted = set(grp["number"].astype(int))
        if not f.exists():
            continue
        for line in f.open(encoding="utf-8"):
            if not line.strip():
                continue
            rec = json.loads(line)
            if rec.get("number") in wanted and "pr" in rec:
                nodes = rec["pr"]["reviews"]["nodes"]
                out[(repo, rec["number"])] = sum(1 for r in nodes if r.get("state") == "CHANGES_REQUESTED")
    return pd.Series(
        [out.get((r, int(n)), 0) for r, n in zip(rows["repo"], rows["number"], strict=True)], index=rows.index
    )


def build_population(df: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """Rejected and revised APRs of the RQ1 analysis set, with the outcome type and the revision basis."""
    data = rq1.analysis_set(df)
    apr = data[data["group"] == "apr"].copy()
    merged = apr["merged"].astype(bool)
    cr_counts = changes_requested_counts(apr[merged])  # before the column below exists
    apr["changes_requested_reviews"] = 0
    apr.loc[merged, "changes_requested_reviews"] = cr_counts
    cr = apr["changes_requested_reviews"] > 0
    bc = apr["buildci_changed_review"].fillna(False).astype(bool)
    apr["outcome"] = None
    apr.loc[~merged, "outcome"] = "rejected"
    apr.loc[merged & (cr | bc), "outcome"] = "revised"
    apr["revised_basis"] = ""
    apr.loc[merged & cr & ~bc, "revised_basis"] = "changes_requested"
    apr.loc[merged & ~cr & bc, "revised_basis"] = "buildci_followup"
    apr.loc[merged & cr & bc, "revised_basis"] = "both"
    apr["agent"] = apr["agent_tool"].fillna("unknown")
    counts = {
        "apr_analysis_set": len(apr),
        "rejected": int((apr["outcome"] == "rejected").sum()),
        "revised": int((apr["outcome"] == "revised").sum()),
        "merged_clean": int((merged & apr["outcome"].isna()).sum()),
        "revised_by_changes_requested": int((apr["revised_basis"] == "changes_requested").sum()),
        "revised_by_buildci_followup": int((apr["revised_basis"] == "buildci_followup").sum()),
        "revised_by_both": int((apr["revised_basis"] == "both").sum()),
        "buildci_review_edit_unknown": int((merged & apr["buildci_changed_review"].isna()).sum()),
    }
    pop = apr[apr["outcome"].notna()].copy()
    cols = ["repo", "number", "pr_url", "agent", "outcome", "revised_basis", "changes_requested_reviews"]
    return pop[cols].sort_values(["repo", "number"]).reset_index(drop=True), counts


def plan_allocation(pop: pd.DataFrame, n: int) -> tuple[dict, dict[tuple[str, str | None], int]]:
    """Strata information and the allocation per cell: proportional by agent, then by outcome within an agent
    when its allocation covers every outcome present. A cell is (agent, outcome) or (agent, None)."""
    strata: dict = {}
    cells: dict[tuple[str, str | None], int] = {}
    agent_n = allocate(pop.groupby("agent").size().to_dict(), n)
    for agent, k in agent_n.items():
        sub = pop[pop["agent"] == agent]
        if k == 0:
            strata[agent] = {"population": len(sub), "sample": 0}
            cells[(agent, None)] = 0
            continue
        out_sizes = sub.groupby("outcome").size().to_dict()
        by_outcome = len(out_sizes) > 1 and k >= len(out_sizes)
        alloc = allocate(out_sizes, k) if by_outcome else {None: k}
        for outcome, kk in alloc.items():
            cells[(agent, outcome)] = kk
        strata[agent] = {
            "population": len(sub),
            "sample": k,
            "by_outcome": by_outcome,
            "outcome_population": {k2: int(v) for k2, v in out_sizes.items()},
            "outcome_sample": {str(k2): v for k2, v in alloc.items()} if by_outcome else None,
        }
    return strata, cells


def cell_of(agent: str, outcome: str, cells: dict[tuple[str, str | None], int]) -> tuple[str, str | None]:
    """The allocation cell a unit (agent, outcome) belongs to."""
    return (agent, outcome) if (agent, outcome) in cells else (agent, None)


def draw_sample(pop: pd.DataFrame, seed: int | None = None) -> tuple[pd.DataFrame, dict]:
    """Stratified proportional sample by agent, then by outcome within an agent when feasible (see module doc)."""
    seed = config.SEED if seed is None else seed
    N = len(pop)
    n = cochran_n(N)
    info: dict = {
        "population_n": N,
        "cochran_n0": CFG["z"] ** 2 * CFG["p"] * (1 - CFG["p"]) / CFG["margin"] ** 2,
        "sample_n": n,
        "take_all": n >= N,
        "strata": {},
    }
    if N == 0:
        return pop.assign(stratum="", calibration=False), info
    info["strata"], cells = plan_allocation(pop, n)
    picked = []
    for (agent, outcome), kk in cells.items():
        if kk == 0:
            continue
        sub = pop[pop["agent"] == agent]
        cell = sub if outcome is None else sub[sub["outcome"] == outcome]
        rng = random.Random(f"{seed}:{agent}:{outcome}")
        rows = cell.sort_values(["repo", "number"]).index.tolist()
        picked += rng.sample(rows, kk) if kk < len(rows) else rows
    s = pop.loc[sorted(picked)].copy().reset_index(drop=True)
    s["stratum"] = s["agent"] + "/" + s["outcome"]
    rng = random.Random(f"{seed}:calibration")
    k_cal = math.ceil(CFG["calibration_share"] * len(s))
    cal = set(rng.sample(range(len(s)), k_cal))
    s["calibration"] = [i in cal for i in range(len(s))]
    info["calibration_n"] = k_cal
    info["sample_by_outcome"] = {o: int((s["outcome"] == o).sum()) for o in OUTCOMES}
    return s, info


def cmd_sample(force: bool = False) -> None:
    out = D / "rq2_sample.csv"
    D.mkdir(parents=True, exist_ok=True)
    if out.exists() and not force:
        print(f"{out.name} exists and is frozen; use --force to redraw (invalidates coding sheets)")
        return
    df = pd.read_csv(IN, low_memory=False)
    pop, counts = build_population(df)
    pop.to_csv(D / "rq2_population.csv.gz", index=False)
    s, info = draw_sample(pop)
    s.to_csv(out, index=False)
    (D / "rq2_sampling.json").write_text(json.dumps({"counts": counts, **info}, indent=2) + "\n", "utf-8")
    print(json.dumps({"counts": counts, "sample_n": info["sample_n"], "population_n": info["population_n"]}))


# --- sample repair (decision 8, 2026-12-06) ---------------------------------------------------------------------
REPAIR_LOG = "sample_repair.csv"
SAMPLE_COLS = [
    "repo", "number", "pr_url", "agent", "outcome", "revised_basis", "changes_requested_reviews", "stratum",
    "calibration",
]  # fmt: skip


def repair_sample(
    pop: pd.DataFrame, sample: pd.DataFrame, assignment: pd.DataFrame, seed: int | None = None
) -> tuple[pd.DataFrame, pd.DataFrame, dict, pd.DataFrame]:
    """Repair a frozen stratified sample after the population changed (merge-commit fix), instead of redrawing it.

    Valid for stratified simple random sampling: an SRS restricted to the units that are still eligible is an SRS
    of the eligible part of the stratum, and extending it with an SRS of the eligible not-yet-sampled units gives an
    SRS of the (new) target size. Steps (parameters unchanged):
    - recompute the Cochran + FPC target and the proportional allocation of the new population;
    - drop sampled PRs that left the population; keep every other sampled PR with its calibration flag and
      assignment (its agent / outcome / revised_basis columns are refreshed from the new population);
    - per cell: too few kept -> draw the missing units by seeded SRS from the eligible non-sampled units; too many
      -> drop the surplus by seeded SRS among the non-validation rows (a validation row that is still eligible is
      never dropped);
    - every dropped validation row is replaced by one newly drawn row (seeded SRS among the added rows) that
      becomes a validation row of the same coder, so the coders keep their shares.
    Returns (sample, assignment, repair info, log of dropped / added / restratified PRs)."""
    seed = config.SEED if seed is None else seed
    N = len(pop)
    n = cochran_n(N)
    strata, cells = plan_allocation(pop, n)
    pop_idx = pop.set_index(["repo", "number"])
    role = {
        (r, int(k)): (ro, v)
        for r, k, ro, v in assignment[["repo", "number", "role", "validator"]].itertuples(index=False)
    }
    log: list[dict] = []
    old = sample.copy()
    old["number"] = old["number"].astype(int)

    def label(cell) -> str:
        return f"{cell[0]}/{cell[1] or '*'}"

    def stratum_of(agent, outcome) -> str:
        return f"{agent}/{outcome}"

    kept_rows, dropped_val = [], []
    for r in old.itertuples(index=False):
        key = (r.repo, int(r.number))
        ro, v = role.get(key, ("llm_only", ""))
        if key not in pop_idx.index:
            log.append({"repo": r.repo, "number": key[1], "action": "dropped", "reason": "not_in_population",
                        "stratum": r.stratum, "role": ro, "validator": v})  # fmt: skip
            if ro == "validation":
                dropped_val.append(v)
            continue
        p = pop_idx.loc[key]
        row = {"repo": r.repo, "number": key[1], "pr_url": p["pr_url"], "agent": p["agent"], "outcome": p["outcome"],
               "revised_basis": p["revised_basis"], "changes_requested_reviews": int(p["changes_requested_reviews"]),
               "stratum": stratum_of(p["agent"], p["outcome"]), "calibration": bool(r.calibration)}  # fmt: skip
        if row["stratum"] != r.stratum:
            log.append({"repo": r.repo, "number": key[1], "action": "restratified", "reason": f"was {r.stratum}",
                        "stratum": row["stratum"], "role": ro, "validator": v})  # fmt: skip
        kept_rows.append(row)
    kept = pd.DataFrame(kept_rows, columns=SAMPLE_COLS)
    kept_keys = set(zip(kept["repo"], kept["number"], strict=True))
    new_val = {k for k, (ro, _) in role.items() if ro == "validation"}

    per_cell = {}
    added_keys: list[tuple[str, int]] = []
    drop_keys: set[tuple[str, int]] = set()
    unresolved = []
    for cell, target in cells.items():
        agent, outcome = cell
        in_cell = pop[(pop["agent"] == agent) & ((pop["outcome"] == outcome) if outcome else True)]
        cell_keys = set(zip(in_cell["repo"], in_cell["number"].astype(int), strict=True))
        have = sorted(k for k in kept_keys if k in cell_keys)
        entry = {"kept": len(have), "target": target, "dropped_surplus": 0, "added": 0}
        if len(have) > target:
            cands = [k for k in have if k not in new_val]
            surplus = len(have) - target
            take = min(surplus, len(cands))
            gone = random.Random(f"{seed}:repair:drop:{agent}:{outcome}").sample(cands, take) if take else []
            if take < surplus:
                unresolved.append({"cell": label(cell), "surplus_left": surplus - take})
            for k in gone:
                drop_keys.add(k)
                ro, v = role.get(k, ("llm_only", ""))
                log.append({"repo": k[0], "number": k[1], "action": "dropped", "reason": "surplus_in_stratum",
                            "stratum": stratum_of(agent, kept.set_index(["repo", "number"]).loc[k, "outcome"]),
                            "role": ro, "validator": v})  # fmt: skip
            entry["dropped_surplus"] = len(gone)
        elif len(have) < target:
            pool = sorted(cell_keys - kept_keys)
            take = min(target - len(have), len(pool))
            add = random.Random(f"{seed}:repair:add:{agent}:{outcome}").sample(pool, take)
            if take < target - len(have):
                unresolved.append({"cell": label(cell), "missing_left": target - len(have) - take})
            added_keys += add
            entry["added"] = len(add)
        per_cell[label(cell)] = entry

    added_rows = []
    for k in sorted(added_keys):
        p = pop_idx.loc[k]
        added_rows.append({"repo": k[0], "number": k[1], "pr_url": p["pr_url"], "agent": p["agent"], "outcome": p["outcome"],
                           "revised_basis": p["revised_basis"], "changes_requested_reviews": int(p["changes_requested_reviews"]),
                           "stratum": stratum_of(p["agent"], p["outcome"]), "calibration": False})  # fmt: skip
    parts = [kept[~kept.set_index(["repo", "number"]).index.isin(list(drop_keys))]]
    if added_rows:
        parts.append(pd.DataFrame(added_rows, columns=SAMPLE_COLS))
    out = pd.concat(parts)
    # replacement of dropped validation rows: seeded SRS among the added rows, same coder
    repl: dict[tuple[str, int], str] = {}
    wanted = sorted(dropped_val)
    pick_n = min(len(wanted), len(added_keys))
    picked = random.Random(f"{seed}:repair:validation").sample(sorted(added_keys), pick_n)
    for k, v in zip(sorted(picked), wanted, strict=False):
        repl[k] = v
    out["calibration"] = [
        bool(c) or (r, int(nn)) in repl
        for r, nn, c in zip(out["repo"], out["number"], out["calibration"], strict=True)
    ]
    out = out.sort_values(["repo", "number"]).reset_index(drop=True)
    arows = []
    for r, nn in zip(out["repo"], out["number"], strict=True):
        k = (r, int(nn))
        if k in repl:
            ro, v = "validation", repl[k]
        else:
            ro, v = role.get(k, ("llm_only", ""))
        arows.append({"repo": r, "number": int(nn), "role": ro, "validator": v})
    asg = pd.DataFrame(arows, columns=["repo", "number", "role", "validator"])
    for k in sorted(added_keys):
        ro, v = ("validation", repl[k]) if k in repl else ("llm_only", "")
        log.append({"repo": k[0], "number": k[1], "action": "added",
                    "reason": "replaces_dropped_validation_row" if k in repl else "deficit_in_stratum",
                    "stratum": stratum_of(pop_idx.loc[k, "agent"], pop_idx.loc[k, "outcome"]), "role": ro, "validator": v})  # fmt: skip
    logdf = pd.DataFrame(log, columns=["repo", "number", "action", "reason", "stratum", "role", "validator"])
    info = {
        "population_n": N,
        "cochran_n0": CFG["z"] ** 2 * CFG["p"] * (1 - CFG["p"]) / CFG["margin"] ** 2,
        "sample_n": n,
        "take_all": n >= N,
        "strata": strata,
        "calibration_n": int(out["calibration"].sum()),
        "sample_by_outcome": {o: int((out["outcome"] == o).sum()) for o in OUTCOMES},
        "repair": {
            "date": "2026-12-06",
            "method": "stratified SRS repair (restrict to eligible units, extend by seeded SRS of the eligible non-sampled units)",
            "sample_before": len(old),
            "sample_after": len(out),
            "dropped_not_in_population": int(
                ((logdf["action"] == "dropped") & (logdf["reason"] == "not_in_population")).sum()
            ),
            "dropped_surplus": int(
                ((logdf["action"] == "dropped") & (logdf["reason"] == "surplus_in_stratum")).sum()
            ),
            "added": len(added_keys),
            "restratified": int((logdf["action"] == "restratified").sum()),
            "validation_rows_dropped": len(dropped_val),
            "validation_rows_replaced": len(repl),
            "validation_rows_not_replaced": len(dropped_val) - len(repl),
            "per_cell": per_cell,
            "unresolved": unresolved,
        },
    }
    return out, asg, info, logdf


def cmd_repair_sample() -> dict:
    """Repair rq2_sample.csv / rq2_assignment.csv after a population change (see `repair_sample`); also writes
    the repair log, the change list of the human sheets (the sheets themselves are never touched) and the LLM
    batch list of the added PRs (coding/llm_batches/batch_08.txt)."""
    df = pd.read_csv(IN, low_memory=False)
    pop, counts = build_population(df)
    sample = pd.read_csv(D / "rq2_sample.csv")
    asg = pd.read_csv(D / "rq2_assignment.csv", keep_default_na=False)
    old_pop = pd.read_csv(D / "rq2_population.csv.gz")
    new_sample, new_asg, info, logdf = repair_sample(pop, sample, asg)
    pop_before = {}
    _, cells = plan_allocation(pop, info["sample_n"])
    for r in old_pop.itertuples(index=False):
        c = cell_of(r.agent, r.outcome, cells)
        pop_before[f"{c[0]}/{c[1] or '*'}"] = pop_before.get(f"{c[0]}/{c[1] or '*'}", 0) + 1
    for lab, e in info["repair"]["per_cell"].items():
        e["population_before"] = pop_before.get(lab, 0)
        e["population_after"] = int(
            sum(
                1
                for r in pop.itertuples(index=False)
                if f"{cell_of(r.agent, r.outcome, cells)[0]}/{cell_of(r.agent, r.outcome, cells)[1] or '*'}"
                == lab
            )
        )
    before = Counter(sample["stratum"])
    after = Counter(new_sample["stratum"])
    info["repair"]["per_stratum_sample"] = {
        k: {"before": before.get(k, 0), "after": after.get(k, 0)} for k in sorted(set(before) | set(after))
    }
    info["repair"]["population_n_before"] = len(old_pop)
    info["repair"]["sample_n_before_target"] = json.loads((D / "rq2_sampling.json").read_text("utf-8"))[
        "sample_n"
    ]
    pop.to_csv(D / "rq2_population.csv.gz", index=False)
    new_sample.to_csv(D / "rq2_sample.csv", index=False)
    new_asg.to_csv(D / "rq2_assignment.csv", index=False)
    (D / "rq2_sampling.json").write_text(json.dumps({"counts": counts, **info}, indent=2) + "\n", "utf-8")
    logdf.to_csv(D / REPAIR_LOG, index=False)
    v = logdf[logdf["role"] == "validation"]
    ch = v[v["action"].isin(["dropped", "added"])].assign(
        action=lambda d: d["action"].map({"dropped": "removed", "added": "added"})
    )
    (D / "coding").mkdir(exist_ok=True)
    ch[["validator", "repo", "number", "action"]].sort_values(
        ["validator", "action", "repo", "number"]
    ).to_csv(D / "coding" / "sheet_changes.csv", index=False)
    added = logdf[logdf["action"] == "added"]
    if len(added):
        LLM_BATCH_DIR.mkdir(parents=True, exist_ok=True)
        paths = [f"data/analysis/rq2/packets/{_slug(r.repo, int(r.number))}.md" for r in added.itertuples()]
        (LLM_BATCH_DIR / "batch_08.txt").write_text("\n".join(sorted(paths)) + "\n", "utf-8")
    print(
        json.dumps({k: v for k, v in info["repair"].items() if k not in ("per_cell", "per_stratum_sample")})
    )
    return info


PACKET_SECTIONS = ("Follow-up commits", "Build/CI changes in follow-up commits")


def packet_sections(text: str, names: tuple[str, ...] = PACKET_SECTIONS) -> dict[str, str]:
    """Text of the named `## ` sections of an evidence packet."""
    parts = re.split(r"(?m)^## ", text)
    out = {}
    for part in parts[1:]:
        head, _, body = part.partition("\n")
        if head.strip() in names:
            out[head.strip()] = body.strip()
    return out


def cmd_recode_list(old_dir: Path) -> list[str]:
    """Kept PRs (packet in `old_dir` and in the sample, not in batch_08) whose follow-up or build/CI section changed:
    write their packet paths to coding/llm_batches/batch_09_recode.txt."""
    sample = pd.read_csv(D / "rq2_sample.csv")
    added = set()
    b8 = LLM_BATCH_DIR / "batch_08.txt"
    if b8.exists():
        added = {x.strip() for x in b8.read_text("utf-8").splitlines() if x.strip()}
    changed = []
    for r in sample.itertuples():
        rel = f"data/analysis/rq2/packets/{_slug(r.repo, int(r.number))}.md"
        old, new = old_dir / Path(rel).name, D / "packets" / Path(rel).name
        if rel in added or not old.exists() or not new.exists():
            continue
        if packet_sections(old.read_text("utf-8")) != packet_sections(new.read_text("utf-8")):
            changed.append(rel)
    (LLM_BATCH_DIR / "batch_09_recode.txt").write_text(
        "\n".join(changed) + ("\n" if changed else ""), "utf-8"
    )
    print(json.dumps({"recode": len(changed)}))
    return changed


# --- evidence ----------------------------------------------------------------------------------------------
CHECK_NODE = (
    "nodes{__typename ... on CheckRun{name conclusion databaseId detailsUrl title summary "
    "annotations(first:%(ann)d){nodes{path annotationLevel title message}}} "
    "... on StatusContext{context state targetUrl}}"
)


COMMIT_PAGE_INFO = "pageInfo{hasNextPage endCursor}"
COMMIT_FIELDS = "oid url messageHeadline authoredDate author{name user{login}}"


def evidence_query(repo: str, number: int) -> str:
    owner, name = repo.split("/", 1)
    nodes = CHECK_NODE % {"ann": CFG["annotations_page"]}
    ctx = "statusCheckRollup{contexts(first:" + str(CFG["contexts_page"]) + "){" + nodes + "}}"
    person = "author{login __typename}"
    commit_nodes = (
        f"nodes{{commit{{oid url messageHeadline authoredDate author{{name user{{login}}}} {ctx}}}}}"
    )
    return (
        "query{rateLimit{cost remaining} "
        f'repository(owner:"{owner}",name:"{name}"){{pullRequest(number:{number}){{ '
        "title body state createdAt closedAt merged headRefOid "
        f"reviews(first:{CFG['reviews_page']}){{totalCount nodes{{state submittedAt body {person}}}}} "
        f"reviewThreads(first:{CFG['threads_page']}){{totalCount nodes{{isOutdated isResolved path line "
        f"comments(first:10){{nodes{{body {person}}}}}}}}} "
        f"comments(first:{CFG['comments_page']}){{totalCount nodes{{body createdAt {person}}}}} "
        f"commits(first:{CFG['commits_page']}){{totalCount {COMMIT_PAGE_INFO} nodes{{commit{{{COMMIT_FIELDS}}}}}}} "
        f"firstCommit: commits(first:1){{{commit_nodes}}} lastCommit: commits(last:1){{{commit_nodes}}}"
        "}}}"
    )


def _slug(repo: str, number: int) -> str:
    return f"{repo.replace('/', '__')}__{number}"


def is_bot(actor: dict | None) -> bool:
    login = ((actor or {}).get("login") or "").lower()
    return (actor or {}).get("__typename") == "Bot" or login.endswith("[bot]") or login in BOT_LOGINS


def _failed_checks(commit_nodes: list[dict]) -> list[dict]:
    """Failed check runs / status contexts of a commit node list with their annotations."""
    out = []
    for n in commit_nodes or []:
        roll = (n["commit"].get("statusCheckRollup") or {}).get("contexts", {}).get("nodes", [])
        for c in roll:
            if c.get("__typename") == "CheckRun" and (c.get("conclusion") or "").upper() in (
                "FAILURE",
                "TIMED_OUT",
            ):
                anns = [a for a in ((c.get("annotations") or {}).get("nodes") or []) if a.get("message")]
                out.append(
                    {
                        "name": c.get("name"),
                        "conclusion": c.get("conclusion"),
                        "run_id": c.get("databaseId"),
                        "title": c.get("title") or "",
                        "summary": (c.get("summary") or "")[:500],
                        "annotations": anns,
                    }
                )
            elif c.get("__typename") == "StatusContext" and (c.get("state") or "").upper() in (
                "FAILURE",
                "ERROR",
            ):
                out.append({"name": c.get("context"), "conclusion": c.get("state"), "annotations": []})
    return out


_ANCHORS: dict | None = None


def review_anchor_of(repo: str, number: int) -> dict | None:
    """Row of review_anchor.csv (decision 7) for one PR, or None when the PR has no row."""
    global _ANCHORS
    if _ANCHORS is None:
        _ANCHORS = api_flatten.load_anchors()
    return _ANCHORS.get((repo, number))


def followup_split(repo: str, number: int, created: str):
    """Commits authored strictly after this time are follow-ups: the review anchor of decision 7, the same rule as
    api_flatten.split_time (first ReadyForReviewEvent for draft-created PRs, `createdAt` otherwise, +infinity for
    a draft never marked ready). A PR without an anchor row falls back to `createdAt`."""
    created_dt = api_flatten.parse_time(created)
    anchor = review_anchor_of(repo, number)
    return created_dt if anchor is None else api_flatten.split_time(anchor, created_dt)


def normalise_evidence(pr: dict, repo: str, number: int, origin: str) -> dict:
    """Unified evidence record from a GraphQL PR (live fetch) or a raw collection record (offline)."""
    created = pr.get("createdAt") or ""
    split = followup_split(repo, number, created)
    commits = [n["commit"] for n in (pr.get("commits") or {}).get("nodes", [])]
    parents = (
        merge_commits.load_parent_counts()
    )  # merge commits (>= 2 parents) are no follow-ups (decision 8)
    followups = [
        {
            "oid": c["oid"],
            "headline": c.get("messageHeadline") or (c.get("message") or "").split("\n")[0],
            "author": ((c.get("author") or {}).get("user") or {}).get("login")
            or (c.get("author") or {}).get("name"),
            "url": c.get("url") or f"https://github.com/{repo}/commit/{c['oid']}",
            "authored_at": c.get("authoredDate"),
        }
        for c in commits
        if split is not None
        and (authored := api_flatten.parse_time(c.get("authoredDate"))) is not None
        and authored > split
        and not merge_commits.is_merge_commit(
            parents.get(c["oid"]), c.get("messageHeadline") or (c.get("message") or "").split("\n")[0]
        )
    ]
    reviews = [
        {
            "state": r.get("state"),
            "author": (r.get("author") or {}).get("login"),
            "bot": is_bot(r.get("author")),
            "body": r.get("body") or "",
        }
        for r in (pr.get("reviews") or {}).get("nodes", [])
    ]
    threads = []
    for t in (pr.get("reviewThreads") or {}).get("nodes", []):
        cs = [
            {
                "author": (c.get("author") or {}).get("login"),
                "bot": is_bot(c.get("author")),
                "body": c.get("body") or "",
            }
            for c in (t.get("comments") or {}).get("nodes", [])
        ]
        threads.append(
            {"path": t.get("path"), "line": t.get("line"), "outdated": t.get("isOutdated"), "comments": cs}
        )
    issue = [
        {
            "author": (c.get("author") or {}).get("login"),
            "bot": is_bot(c.get("author")),
            "body": c.get("body") or "",
        }
        for c in (pr.get("comments") or {}).get("nodes", [])
    ]
    issue.sort(key=lambda c: c["bot"])  # non-bot first
    oids = [c["oid"] for c in commits]
    first = (pr.get("firstCommit") or {}).get("nodes", [])
    last = (pr.get("lastCommit") or {}).get("nodes", [])
    for node in (*first, *last):
        oids.append(node["commit"]["oid"])
    if pr.get("headRefOid"):
        oids.append(pr["headRefOid"])
    return {
        "repo": repo,
        "number": number,
        "origin": origin,  # graphql (full) or raw_collection (reviews text only partly available)
        "title": pr.get("title") or "",
        "body": pr.get("body") or "",
        "state": pr.get("state"),
        "created_at": created,
        "merged": pr.get("merged"),
        "head_sha": pr.get("headRefOid"),
        "commit_oids": sorted(set(oids)),
        "reviews": reviews,
        "review_threads": threads,
        "issue_comments": issue,
        "followup_commits": followups,
        "failed_checks_first": _failed_checks(first),
        "failed_checks_last": _failed_checks(last),
    }


def load_raw_pr(repo: str, number: int) -> dict | None:
    f = API_DIR / f"{repo.replace('/', '__')}.jsonl"
    if not f.exists():
        return None
    for line in f.open(encoding="utf-8"):
        if line.strip() and f'"number": {number},' in line[:60]:
            rec = json.loads(line)
            if rec.get("number") == number and "pr" in rec:
                return rec["pr"]
    return None


def fetch_graphql(repo: str, number: int) -> dict:
    body = graphql(evidence_query(repo, number))
    pr = ((body.get("data") or {}).get("repository") or {}).get("pullRequest")
    if not pr:
        raise RuntimeError(f"no PR data for {repo}#{number}: {str(body.get('errors'))[:200]}")
    # PRs with more than `commits_page` commits: follow the commit pages (a cut list lost late follow-ups)
    owner, name = repo.split("/", 1)
    c = pr["commits"]
    for _ in range(CFG.get("max_commit_pages", 5)):
        if not c["pageInfo"]["hasNextPage"]:
            break
        q = (
            f'query{{repository(owner:"{owner}",name:"{name}"){{pullRequest(number:{number}){{'
            f'commits(first:{CFG["commits_page"]}, after:"{c["pageInfo"]["endCursor"]}")'
            f"{{{COMMIT_PAGE_INFO} nodes{{commit{{{COMMIT_FIELDS}}}}}}}}}}}}}"
        )
        more = graphql(q)["data"]["repository"]["pullRequest"]["commits"]
        c["nodes"] += more["nodes"]
        c["pageInfo"] = more["pageInfo"]
    rec = normalise_evidence(pr, repo, number, "graphql")
    rec["graphql_cost"] = ((body.get("data") or {}).get("rateLimit") or {}).get("cost")
    return rec


def refresh_followups(ev: dict, raw_pr: dict) -> bool:
    """Recompute the follow-up list (and commit oids) of a cached evidence record from the raw collection's
    commit list (up to 250 commits, merges excluded by parent count; decision 8). The other evidence
    (reviews, comments, checks) is kept. Returns True if the follow-up list changed."""
    new = normalise_evidence(raw_pr, ev["repo"], ev["number"], ev["origin"])
    changed = [c["oid"] for c in new["followup_commits"]] != [c["oid"] for c in ev["followup_commits"]]
    ev["followup_commits"] = new["followup_commits"]
    ev["commit_oids"] = sorted(set(ev["commit_oids"]) | set(new["commit_oids"]))
    return changed


def fetch_rest_annotations(run_id: int, repo: str) -> list[dict]:
    """REST check-run annotations. Gated behind --rest-annotations: it spends the core REST budget, which the
    CI-log download uses until it has finished."""
    proc = subprocess.run(
        ["gh", "api", f"repos/{repo}/check-runs/{run_id}/annotations", "--paginate"],
        capture_output=True, text=True, timeout=120,
    )  # fmt: skip
    if proc.returncode != 0:
        return []
    try:
        return [a for a in json.loads(proc.stdout) if a.get("message")]
    except json.JSONDecodeError:
        return []


# --- archived CI logs ----------------------------------------------------------------------------------------
def runs_by_sha(repo: str) -> dict[str, list[dict]]:
    f = CI_RUNS / f"{repo.replace('/', '__')}.jsonl"
    out: dict[str, list[dict]] = {}
    if not f.exists():
        return out
    for line in f.open(encoding="utf-8"):
        if '"head_sha"' not in line:
            continue
        r = json.loads(line)
        out.setdefault(r["head_sha"], []).append(r)
    return out


def ok_log_runs() -> set[tuple[str, str]]:
    if not CI_INDEX.exists():
        return set()
    idx = pd.read_csv(CI_INDEX, dtype=str)
    ok = idx[idx["status"] == "ok"]
    return set(zip(ok["repo"], ok["run_id"], strict=True))


def log_excerpt(
    zip_path: Path, regex: str | None = None, context: int | None = None, max_lines: int | None = None
) -> str:
    """Error lines (with context) of the job logs inside a downloaded run archive, capped; extracted locally."""
    rx = re.compile(regex or CFG["log_error_regex"])
    context = CFG["log_context_lines"] if context is None else context
    max_lines = max_lines or CFG["log_max_lines"]
    cap = CFG["log_max_line_chars"]
    out: list[str] = []
    with zipfile.ZipFile(zip_path) as z:
        for name in sorted(z.namelist()):
            if name.endswith("system.txt") or "/" in name or not name.endswith(".txt"):
                continue  # top-level numbered files are the job logs
            lines = z.read(name).decode("utf-8", "replace").splitlines()
            hits = [i for i, ln in enumerate(lines) if rx.search(ln)]
            # `##[error]` lines first: they are GitHub's own failure summary
            hits.sort(key=lambda i: ("##[error]" not in lines[i], i))
            seen: set[int] = set()
            block: list[str] = []
            for i in hits:
                lo, hi = max(0, i - context), min(len(lines), i + context + 1)
                new = [j for j in range(lo, hi) if j not in seen]
                if not new:
                    continue
                seen.update(new)
                block += [f"  {lines[j][:cap]}" for j in new]
                if len(block) >= max_lines:
                    break
            if block:
                out.append(f"[{name}]")
                out += block[: max_lines - len(out)]
            if len(out) >= max_lines:
                break
    return "\n".join(out[:max_lines])


def match_logs(ev: dict, ok_runs: set[tuple[str, str]] | None = None) -> list[dict]:
    """Archived failed-run logs whose head_sha is one of the PR's commits."""
    ok_runs = ok_log_runs() if ok_runs is None else ok_runs
    by_sha = runs_by_sha(ev["repo"])
    found = []
    for sha in ev["commit_oids"]:
        for r in by_sha.get(sha, []):
            if (ev["repo"], str(r["id"])) in ok_runs:
                z = CI_LOGS / ev["repo"].replace("/", "__") / f"{r['id']}.zip"
                if z.exists():
                    found.append({"run_id": r["id"], "workflow": r.get("name"), "head_sha": sha, "zip": z})
    return found[: CFG["log_max_runs"]]


# --- evidence summary (sheet columns) ----------------------------------------------------------------------------
TITLE_MAX, DESCRIPTION_MAX, ANNOTATIONS_MAX = 300, 1200, 1500


def _clip(text: str, n: int | None = None) -> str:
    n = n or CFG["cell_max_chars"]
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    return text if len(text) <= n else text[: n - 12] + " [truncated]"


def summarise(
    ev: dict, logs: list[dict], rest_annotations: dict | None = None, diffs: dict | None = None
) -> dict:
    """One flat row per PR: the columns the coder reads, plus the evidence-source flags."""
    reviews = [r for r in ev["reviews"] if r["body"].strip() or r["state"] == "CHANGES_REQUESTED"]
    human_reviews = [r for r in reviews if not r["bot"]]
    thread_comments = [(t, c) for t in ev["review_threads"] for c in t["comments"] if c["body"].strip()]
    human_threads = [(t, c) for t, c in thread_comments if not c["bot"]]
    human_issue = [c for c in ev["issue_comments"] if not c["bot"] and c["body"].strip()]
    failed = {c["name"] for c in ev["failed_checks_first"] + ev["failed_checks_last"]}
    anns = [
        f"{c['name']}: {a.get('path') or ''} {a['message']}"
        for c in ev["failed_checks_first"] + ev["failed_checks_last"]
        for a in c["annotations"]
    ]
    for run_id, extra in (rest_annotations or {}).items():
        anns += [f"run {run_id}: {a.get('path') or ''} {a['message']}" for a in extra]
    excerpts = []
    for lg in logs:
        ex = log_excerpt(lg["zip"])
        if ex:
            excerpts.append(f"== run {lg['run_id']} ({lg['workflow']}) @ {lg['head_sha'][:8]}\n{ex}")
    buildci_text = render_buildci_diffs(ev, diffs)
    sources = {
        "pr_description": bool(ev["body"].strip()),
        "review_discussion": bool(human_reviews or human_threads or human_issue),
        "changes_requested": any(r["state"] == "CHANGES_REQUESTED" for r in ev["reviews"]),
        "followup_commits": bool(ev["followup_commits"]),
        "failed_checks": bool(failed),
        "annotations": bool(anns),
        "ci_log": bool(excerpts),
        "buildci_diff": bool(buildci_text),
    }
    review_txt = "\n".join(
        [f"[review {r['state']} by {r['author']}] {r['body'].strip()}" for r in human_reviews]
        + [
            f"[thread {t['path']}:{t['line']}{' outdated' if t['outdated'] else ''} by {c['author']}] {c['body'].strip()}"
            for t, c in human_threads
        ]
        + [f"[comment by {c['author']}] {c['body'].strip()}" for c in human_issue]
    )
    return {
        "repo": ev["repo"],
        "number": ev["number"],
        "title": _clip(ev["title"], TITLE_MAX),
        "evidence_origin": ev["origin"],
        "description_excerpt": _clip(ev["body"], DESCRIPTION_MAX),
        "n_reviews_human": len(human_reviews),
        "n_changes_requested": sum(r["state"] == "CHANGES_REQUESTED" for r in ev["reviews"]),
        "n_thread_comments_human": len(human_threads),
        "n_issue_comments_human": len(human_issue),
        "review_text": _clip(review_txt),
        "followup_commits": _clip(
            "\n".join(
                f"{c['oid'][:8]} {c['author']}: {c['headline']} ({c['url']})" for c in ev["followup_commits"]
            )
        ),
        "buildci_diffs": buildci_text,
        "failed_checks": _clip("; ".join(sorted(x for x in failed if x))),
        "annotations": _clip("\n".join(anns), ANNOTATIONS_MAX),
        "log_excerpt": _clip("\n".join(excerpts)),
        "n_log_runs": len(logs),
        **{f"src_{k}": v for k, v in sources.items()},
        "evidence_any": any(v for k, v in sources.items() if k != "pr_description"),
    }


def cmd_evidence(
    fetch: bool = True,
    limit: int | None = None,
    rest_annotations: bool = False,
    refresh: bool = False,
    refresh_followups_only: bool = False,
) -> None:
    sample = pd.read_csv(D / "rq2_sample.csv")
    cache = D / "evidence"
    cache.mkdir(parents=True, exist_ok=True)
    ok_runs = ok_log_runs()
    rows = []
    refreshed = 0
    todo = sample if limit is None else sample.head(limit)
    for rec in todo.itertuples():
        f = cache / f"{_slug(rec.repo, rec.number)}.json"
        cached = json.loads(f.read_text("utf-8")) if f.exists() else None
        if cached and not refresh and (cached["origin"] == "graphql" or not fetch):
            ev = cached
            if refresh_followups_only and (raw := load_raw_pr(rec.repo, int(rec.number))) is not None:
                if refresh_followups(
                    ev, raw
                ):  # decision 8: merges by parent count, commit list of the collection
                    refreshed += 1
                    f.write_text(json.dumps(ev, indent=1), "utf-8")
        else:
            ev = None
            if fetch:
                try:
                    ev = fetch_graphql(rec.repo, int(rec.number))
                except Exception as exc:  # log and continue; offline fallback below
                    print(f"{rec.repo}#{rec.number}: fetch failed ({str(exc)[:120]}), using raw collection")
            if ev is None:
                raw = load_raw_pr(rec.repo, int(rec.number))
                if raw is None:
                    print(f"{rec.repo}#{rec.number}: no raw record, skipped")
                    continue
                ev = normalise_evidence(raw, rec.repo, int(rec.number), "raw_collection")
            f.write_text(json.dumps(ev, indent=1), "utf-8")
        extra = {}
        if rest_annotations:
            for c in ev["failed_checks_first"] + ev["failed_checks_last"]:
                if c.get("run_id") and c["run_id"] not in extra:
                    extra[c["run_id"]] = fetch_rest_annotations(c["run_id"], rec.repo)
        row = summarise(ev, match_logs(ev, ok_runs), extra, load_diffs(ev))
        rows.append(row)
    out = pd.DataFrame(rows)
    out.to_csv(D / "rq2_evidence_index.csv", index=False)
    if refresh_followups_only:
        print(f"follow-up lists changed in {refreshed} cached evidence files")
    print(
        f"{len(out)} evidence rows; with any evidence {int(out['evidence_any'].sum()) if len(out) else 0}; with log {int(out['src_ci_log'].sum()) if len(out) else 0}"
    )


# --- build/CI diffs of follow-up commits (decision 6, 2026-12-05) ----------------------------------------------
COMMIT_FILES_PAGE = 300  # GitHub returns at most this many files per commit; more are cut off (not paginated)


def diffs_dir(repo: str) -> Path:
    return D / "commit_diffs" / repo.replace("/", "__")


def filter_commit_files(payload: dict) -> dict:
    """Commit record of the diff cache from a REST `commits/{sha}` answer: only files matching the build/CI patterns."""
    files = payload.get("files") or []
    kept = [
        {
            "filename": f["filename"],
            "status": f.get("status"),
            "additions": f.get("additions", 0),
            "deletions": f.get("deletions", 0),
            **({"patch": f["patch"]} if f.get("patch") is not None else {}),
        }
        for f in files
        if match_path(f.get("filename") or "")
    ]
    return {
        "sha": payload.get("sha"),
        "status": "ok",
        "files": kept,
        "n_files_total": len(files),
        "n_buildci_files": len(kept),
        "files_truncated": len(files) >= COMMIT_FILES_PAGE,
    }


def fetch_commit_diff(client: RestClient, repo: str, sha: str) -> dict | None:
    """Fetch one commit; None when the call failed in a way worth retrying on the next run."""
    code, body = client.request([f"repos/{repo}/commits/{sha}"])
    if code == 200:
        try:
            rec = filter_commit_files(json.loads(body))
        except (json.JSONDecodeError, TypeError, KeyError):
            return None
        rec["sha"] = sha
        return rec
    return {"sha": sha, "status": str(code), "files": [], "n_files_total": 0, "n_buildci_files": 0}


def followup_pairs() -> list[tuple[str, str]]:
    """Unique (repo, sha) of every follow-up commit in the evidence cache, sorted."""
    pairs = set()
    for f in sorted((D / "evidence").glob("*.json")):
        try:
            ev = json.loads(f.read_text("utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        pairs.update((ev["repo"], c["oid"]) for c in ev.get("followup_commits", []))
    return sorted(pairs)


def load_diffs(ev: dict) -> dict:
    """Cached diff records of the follow-up commits of one evidence record, by sha."""
    out = {}
    for c in ev.get("followup_commits", []):
        f = diffs_dir(ev["repo"]) / f"{c['oid']}.json"
        if f.exists():
            try:
                out[c["oid"]] = json.loads(f.read_text("utf-8"))
            except (json.JSONDecodeError, OSError):
                pass
    return out


def render_buildci_diffs(ev: dict, diffs: dict | None) -> str:
    """Section text: per follow-up commit with build/CI files its headline, then each file with its patch. Commits whose
    diff is unavailable say so; commits without build/CI files appear only in the follow-up commit list."""
    if diffs is None:
        return ""
    blocks = []
    for c in ev.get("followup_commits", []):
        rec = diffs.get(c["oid"])
        head = f"{c['oid'][:8]} {c['headline']}"
        if rec is None:
            blocks.append(f"{head}\n  (build/CI diff not collected)")
        elif rec["status"] != "ok":
            blocks.append(f"{head}\n  (build/CI diff unavailable: HTTP {rec['status']})")
        elif rec["n_buildci_files"]:
            lines = [head]
            for f in rec["files"]:
                lines.append(f"  {f['filename']} (+{f['additions']}/-{f['deletions']})")
                if f.get("patch") is None:
                    lines.append("    (no patch available: binary or too large)")
                else:
                    lines += [
                        "    " + ln for ln in _clip(f["patch"], CFG["diff_patch_max_chars"]).split("\n")
                    ]
            if rec.get("files_truncated"):
                lines.append(
                    f"  (GitHub lists at most {COMMIT_FILES_PAGE} files per commit; some files may be missing)"
                )
            blocks.append("\n".join(lines))
    return _clip("\n".join(blocks), CFG["diff_section_max_chars"]) if blocks else ""


def diff_stats(pairs: list[tuple[str, str]]) -> dict:
    st = Counter()
    prs = set()
    for repo, sha in pairs:
        f = diffs_dir(repo) / f"{sha}.json"
        if not f.exists():
            st["missing"] += 1
            continue
        rec = json.loads(f.read_text("utf-8"))
        st[rec["status"]] += 1
        st["commits_with_buildci_file"] += bool(rec["n_buildci_files"])
        st["files_truncated"] += bool(rec.get("files_truncated"))
    for f in sorted((D / "evidence").glob("*.json")):
        ev = json.loads(f.read_text("utf-8"))
        if any(r["n_buildci_files"] for r in load_diffs(ev).values()):
            prs.add((ev["repo"], ev["number"]))
    return {"commits": len(pairs), **dict(st), "prs_with_buildci_diff": len(prs)}


def cmd_diffs(client: RestClient | None = None, workers: int = 4, limit: int | None = None) -> dict:
    pairs = followup_pairs()
    if limit:
        pairs = pairs[:limit]
    todo = [(r, s) for r, s in pairs if not (diffs_dir(r) / f"{s}.json").exists()]
    print(f"{len(pairs)} follow-up commits, {len(pairs) - len(todo)} cached, {len(todo)} to fetch")
    if todo:
        client = client or RestClient()
    done = Counter()

    def one(pair: tuple[str, str]) -> None:
        repo, sha = pair
        try:
            rec = fetch_commit_diff(client, repo, sha)
        except GhError as exc:
            print(f"{repo}@{sha[:8]}: {str(exc)[:120]}")
            rec = None
        if rec is None:
            done["error"] += 1
        else:
            d = diffs_dir(repo)
            d.mkdir(parents=True, exist_ok=True)
            tmp = d / f"{sha}.json.tmp"
            tmp.write_text(json.dumps(rec, indent=1), "utf-8")
            tmp.replace(d / f"{sha}.json")
            done[rec["status"]] += 1
        n = sum(done.values())
        if n % 100 == 0:
            print(f"{n}/{len(todo)} fetched {dict(done)}", flush=True)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(one, todo))
    stats = diff_stats(pairs)
    print(json.dumps({"fetched_now": dict(done), **stats}))
    return stats


# --- shared evidence rendering (coder sheets and LLM packets) -------------------------------------------------
EVIDENCE_FIELDS = (  # key of the summarise() row -> (label, sheet column width)
    ("title", "PR title", 40),
    ("n_changes_requested", "CHANGES_REQUESTED reviews", 11),
    ("followup_commits", "Follow-up commits", 50),
    ("buildci_diffs", "Build/CI changes in follow-up commits", 80),
    ("review_text", "Review / thread / comment text", 80),
    ("failed_checks", "Failed checks", 30),
    ("annotations", "Check annotations", 50),
    ("log_excerpt", "CI log excerpt (archived)", 80),
    ("description_excerpt", "PR description", 50),
    ("evidence_summary", "Evidence available", 36),
)
# Packet section order: strongest evidence first (the order of the coding guide).
PACKET_ORDER = (
    "review_text", "followup_commits", "buildci_diffs", "failed_checks", "annotations", "log_excerpt", "description_excerpt",
)  # fmt: skip


def _blank(v) -> bool:
    return v is None or (isinstance(v, float) and math.isnan(v)) or v == ""


def evidence_summary(row) -> str:
    flags = [c for c in row.keys() if str(c).startswith("src_")]
    return ", ".join(c[4:] for c in flags if row[c] is True or row[c] == "True")


def evidence_view(row) -> dict:
    """Everything a human sees about the evidence of one PR, as plain values per EVIDENCE_FIELDS key. The coder
    sheets and the LLM packets are both rendered from this single view."""
    view = {
        k: ("" if _blank(row.get(k)) else row.get(k))
        for k, _, _ in EVIDENCE_FIELDS
        if k != "evidence_summary"
    }
    view["evidence_summary"] = evidence_summary(row)
    if view["n_changes_requested"] != "":
        view["n_changes_requested"] = int(view["n_changes_requested"])
    return view


def packet_limits_text() -> str:
    return (
        f"Text is truncated deterministically and a cut section ends with `[truncated]`: title {TITLE_MAX} characters, "
        f"PR description {DESCRIPTION_MAX}, check annotations {ANNOTATIONS_MAX}, each other section {CFG['cell_max_chars']}. "
        f"The CI-log excerpt keeps at most {CFG['log_max_lines']} lines per PR from at most {CFG['log_max_runs']} archived "
        f"failed runs ({CFG['log_context_lines']} lines of context around error lines, lines cut at "
        f"{CFG['log_max_line_chars']} characters). Build/CI changes of follow-up commits keep at most "
        f"{CFG['diff_patch_max_chars']} characters of patch per file and {CFG['diff_section_max_chars']} per PR. Comments and reviews written by bots are not included."
    )


def render_packet(row, meta: dict) -> str:
    """Markdown packet with exactly the evidence of the coder sheet; no coding output of any kind."""
    v = evidence_view(row)
    labels = {k: lab for k, lab, _ in EVIDENCE_FIELDS}
    lines = [
        f"# Evidence packet: {meta['repo']}#{meta['number']}",
        "",
        packet_limits_text(),
        "",
        "## Pull request",
        "",
        f"- URL: {meta['pr_url']}",
        f"- Agent: {meta['agent']}",
        f"- Outcome: {meta['outcome']}",
    ]
    if not _blank(meta.get("revised_basis")):
        lines.append(f"- Revised basis: {meta['revised_basis']}")
    lines += [
        f"- Title: {v['title'] or '(none)'}",
        f"- CHANGES_REQUESTED reviews: {v['n_changes_requested'] if v['n_changes_requested'] != '' else '0'}",
        f"- Evidence available: {v['evidence_summary'] or '(none)'}",
    ]
    for key in PACKET_ORDER:
        lines += ["", f"## {labels[key]}", "", str(v[key]).strip() or "(none)"]
    return "\n".join(lines) + "\n"


def cmd_packets(force: bool = False, limit: int | None = None) -> dict:
    sample = pd.read_csv(D / "rq2_sample.csv")
    out = D / "packets"
    out.mkdir(parents=True, exist_ok=True)
    ok_runs = ok_log_runs()
    stat = {"sample_n": len(sample), "written": 0, "kept": 0, "missing_evidence": 0, "unreadable": 0}
    todo = sample if limit is None else sample.head(limit)
    for rec in todo.itertuples():
        slug = _slug(rec.repo, rec.number)
        ev_file = D / "evidence" / f"{slug}.json"
        target = out / f"{slug}.md"
        if not ev_file.exists():
            stat["missing_evidence"] += 1
            continue
        if target.exists() and not force:
            stat["kept"] += 1
            continue
        try:
            ev = json.loads(ev_file.read_text("utf-8"))
        except (json.JSONDecodeError, OSError):  # the evidence job may still be writing this file
            stat["unreadable"] += 1
            continue
        meta = {k: getattr(rec, k) for k in ("repo", "number", "pr_url", "agent", "outcome", "revised_basis")}
        row = summarise(ev, match_logs(ev, ok_runs), None, load_diffs(ev))
        target.write_text(render_packet(row, meta), "utf-8")
        stat["written"] += 1
    sizes = sorted(len(p.read_text("utf-8")) for p in out.glob("*.md"))
    if sizes:
        stat["packets_total"] = len(sizes)
        stat["chars_median"] = sizes[len(sizes) // 2]
        stat["chars_p90"] = sizes[min(len(sizes) - 1, math.ceil(0.9 * len(sizes)) - 1)]
        stat["chars_max"] = sizes[-1]
    print(json.dumps(stat))
    return stat


# --- assignment (validation split, review split) ---------------------------------------------------------------
ROLES = ("validation", "llm_only")
REVIEW_REASONS = ("low_confidence", "spot_check")
REVIEW_DECISIONS = ("agree", "override")
CONFIDENCE = ("high", "medium", "low")
LLM_COLS = (
    "repo", "number", "primary_code", "secondary_code", "confidence", "rationale", "evidence_quote", "model",
    "prompt_sha256",
)  # fmt: skip


def humans() -> list[str]:
    return list(CFG["human_coders"])


def adjudicator_for(validator: str) -> str:
    """Rotation A->B, B->C, C->A: a validation disagreement is adjudicated by a different human."""
    hs = humans()
    return hs[(hs.index(validator) + 1) % len(hs)]


def assign_validation(sample: pd.DataFrame, seed: int | None = None) -> pd.DataFrame:
    """Calibration rows are split disjointly and evenly among the human coders (seeded shuffle, round-robin);
    every other sampled PR has role llm_only. Row order follows the frozen sample."""
    seed = config.SEED if seed is None else seed
    hs = humans()
    cal = sorted(
        (r, int(n))
        for r, n, c in zip(sample["repo"], sample["number"], sample["calibration"], strict=True)
        if c
    )
    random.Random(f"{seed}:validation").shuffle(cal)
    owner = {k: hs[i % len(hs)] for i, k in enumerate(cal)}
    rows = []
    for r, n in zip(sample["repo"], sample["number"], strict=True):
        v = owner.get((r, int(n)), "")
        rows.append({"repo": r, "number": int(n), "role": "validation" if v else "llm_only", "validator": v})
    return pd.DataFrame(rows)


def assign_review(
    assignment: pd.DataFrame, llm: pd.DataFrame, seed: int | None = None, share_: float | None = None
) -> pd.DataFrame:
    """Review rows among the llm_only PRs: every low-confidence row plus a seeded spot-check of ceil(share) of the
    other rows; split disjointly among the humans (one round-robin over low then spot rows, so the counts differ
    by at most one overall and within each reason)."""
    seed = config.SEED if seed is None else seed
    share_ = CFG["spot_check_share"] if share_ is None else share_
    hs = humans()
    conf = {(r, int(n)): c for r, n, c in zip(llm["repo"], llm["number"], llm["confidence"], strict=True)}
    keys = sorted(
        (r, int(n))
        for r, n, role in zip(assignment["repo"], assignment["number"], assignment["role"], strict=True)
        if role == "llm_only"
    )
    low = [k for k in keys if conf[k] == "low"]
    rest = [k for k in keys if conf[k] != "low"]
    spot = sorted(random.Random(f"{seed}:spotcheck").sample(rest, math.ceil(share_ * len(rest))))
    random.Random(f"{seed}:review-low").shuffle(low)
    random.Random(f"{seed}:review-spot").shuffle(spot)
    ordered = [(k, "low_confidence") for k in low] + [(k, "spot_check") for k in spot]
    rows = [
        {"repo": k[0], "number": k[1], "reason": reason, "reviewer": hs[i % len(hs)]}
        for i, (k, reason) in enumerate(ordered)
    ]
    return pd.DataFrame(rows, columns=["repo", "number", "reason", "reviewer"])


def assign_human(assignment: pd.DataFrame) -> pd.DataFrame:
    """Assign the remaining PRs blind while accounting for each coder's existing validation rows."""
    coders = humans()
    loads = Counter(assignment.loc[assignment["role"] == "validation", "validator"])
    remaining = assignment.loc[assignment["role"] == "llm_only", ["repo", "number"]]
    keys = sorted(remaining.itertuples(index=False, name=None))
    random.Random(f"{config.SEED}:human").shuffle(keys)
    rows = []
    for repo, number in keys:
        coder = min(coders, key=loads.__getitem__)
        rows.append({"repo": repo, "number": number, "coder": coder})
        loads[coder] += 1
    return pd.DataFrame(rows, columns=["repo", "number", "coder"])


def cmd_assign(force: bool = False) -> None:
    out = D / "rq2_assignment.csv"
    if out.exists() and not force:
        print(
            f"{out.name} exists and is frozen; use --force to recompute (invalidates the validation sheets)"
        )
        return
    asg = assign_validation(pd.read_csv(D / "rq2_sample.csv"))
    asg.to_csv(out, index=False)
    counts = asg[asg["role"] == "validation"]["validator"].value_counts().sort_index().to_dict()
    print(
        json.dumps(
            {
                "rows": len(asg),
                "validation": int((asg["role"] == "validation").sum()),
                "per_validator": counts,
            }
        )
    )


def read_codes(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, dtype=str).fillna("")
    if "number" in df.columns:
        df["number"] = df["number"].astype(int)
    return df


def _optional(path: Path) -> pd.DataFrame | None:
    return read_codes(path) if path.exists() else None


# --- LLM coder -------------------------------------------------------------------------------------------------
def prompt_path() -> Path:
    return config.ROOT / CFG["llm_prompt_file"]


def prompt_sha256() -> str:
    return hashlib.sha256(prompt_path().read_bytes()).hexdigest()


def llm_errors(llm: pd.DataFrame, sample: pd.DataFrame, prompt_hash: str) -> list[str]:
    """Problems of the LLM coder's file (empty list = valid). The codebook is CODES, the single source of truth."""
    errs: list[str] = []
    miss = [c for c in LLM_COLS if c not in llm.columns]
    if miss:
        return [f"missing columns {miss}"]
    nums = pd.to_numeric(llm["number"], errors="coerce")
    if nums.isna().any():
        errs.append("non-numeric PR numbers")
        return errs
    keys = list(zip(llm["repo"], nums.astype(int), strict=True))
    dup = sorted(k for k, c in Counter(keys).items() if c > 1)
    if dup:
        errs.append(f"{len(dup)} PRs coded more than once, e.g. {dup[0]}")
    want = {(r, int(n)) for r, n in zip(sample["repo"], sample["number"], strict=True)}
    absent, extra = sorted(want - set(keys)), sorted(set(keys) - want)
    if absent:
        errs.append(f"{len(absent)} sampled PRs missing, e.g. {absent[0]}")
    if extra:
        errs.append(f"{len(extra)} rows not in the sample, e.g. {extra[0]}")
    bad = sorted({v for v in llm["primary_code"] if v not in CODES})
    if bad:
        errs.append(f"primary_code outside the codebook: {bad}")
    bad = sorted({v for v in llm["secondary_code"] if v and v not in CODES})
    if bad:
        errs.append(f"secondary_code outside the codebook: {bad}")
    bad = sorted({v for v in llm["confidence"] if v not in CONFIDENCE})
    if bad:
        errs.append(f"confidence must be one of {list(CONFIDENCE)}, found {bad}")
    if (llm["rationale"].str.strip() == "").any():
        errs.append("empty rationale")
    if (llm["model"].str.strip() == "").any():
        errs.append("empty model")
    wrong = sorted({v for v in llm["prompt_sha256"] if v != prompt_hash})
    if wrong:
        errs.append(
            f"prompt_sha256 does not match {CFG['llm_prompt_file']} ({prompt_hash[:12]}...): {wrong[:2]}"
        )
    return errs


def load_llm(required: bool = True) -> pd.DataFrame | None:
    path = CODING_DIR / f"coding_{CFG['llm_coder']}.csv"
    if not path.exists():
        if required:
            raise SystemExit(f"{path} is missing (the LLM coding step has not run)")
        return None
    llm = read_codes(path)
    errs = llm_errors(llm, pd.read_csv(D / "rq2_sample.csv"), prompt_sha256())
    if errs:
        raise SystemExit(f"{path.name} is invalid: " + "; ".join(errs))
    return llm


LLM_RAW_DIR = D / "coding" / "llm_raw"
LLM_OUT_KEYS = (
    "repo",
    "number",
    "primary_code",
    "secondary_code",
    "confidence",
    "rationale",
    "evidence_quote",
)


def collect_llm(raw_files: list[Path], model: str, prompt_hash: str) -> pd.DataFrame:
    """Merge the LLM coder's per-batch JSONL outputs (one object per PR, keys LLM_OUT_KEYS) into the LLM_COLS
    table; the pipeline adds `model` and `prompt_sha256`. Raises SystemExit on malformed lines or keys."""
    rows = []
    for f in raw_files:
        for i, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as exc:
                raise SystemExit(f"{f.name}:{i}: not JSON ({exc})") from exc
            if set(obj) != set(LLM_OUT_KEYS):
                raise SystemExit(f"{f.name}:{i}: keys {sorted(obj)} != {sorted(LLM_OUT_KEYS)}")
            rows.append({k: obj[k] for k in LLM_OUT_KEYS} | {"model": model, "prompt_sha256": prompt_hash})
    df = pd.DataFrame(rows, columns=list(LLM_COLS)).fillna("")
    df["number"] = df["number"].astype(int)
    for c in LLM_COLS:
        if c != "number":
            df[c] = df[c].astype(str).str.strip()
    return df.sort_values(["repo", "number"]).reset_index(drop=True)


LLM_BATCH_DIR = D / "coding" / "llm_batches"
LLM_BATCHES = 8


def cmd_llm_batches(force: bool = False) -> None:
    """Write the fixed LLM batch lists: packet paths of the sample, round-robin over the frozen sample order."""
    sample = pd.read_csv(D / "rq2_sample.csv")
    if LLM_BATCH_DIR.exists() and any(LLM_BATCH_DIR.glob("batch_*.txt")) and not force:
        raise SystemExit(f"{LLM_BATCH_DIR} has batch files; they are never overwritten (use --force)")
    LLM_BATCH_DIR.mkdir(parents=True, exist_ok=True)
    paths = [f"data/analysis/rq2/packets/{_slug(r.repo, int(r.number))}.md" for r in sample.itertuples()]
    for i in range(LLM_BATCHES):
        (LLM_BATCH_DIR / f"batch_{i:02d}.txt").write_text("\n".join(paths[i::LLM_BATCHES]) + "\n", "utf-8")
    print(json.dumps({"batches": LLM_BATCHES, "rows": len(paths)}))


def cmd_llm_collect(force: bool = False) -> None:
    """Merge the batch outputs into coding_LLM.csv. Only rows of the current sample are kept (raw rows of PRs that
    left the sample in the repair of decision 8 are skipped and counted); a PR coded in several batch files keeps its
    row of the last file in name order (the re-coding batch batch_09_recode comes after batch_0x); a sampled PR
    without any LLM row is an error."""
    out = CODING_DIR / f"coding_{CFG['llm_coder']}.csv"
    if out.exists() and not force:
        raise SystemExit(f"{out} exists; it is never overwritten (use --force to rebuild it)")
    files = sorted(LLM_RAW_DIR.glob("batch_*.jsonl"))
    if not files:
        raise SystemExit(f"no batch outputs in {LLM_RAW_DIR}")
    sample = pd.read_csv(D / "rq2_sample.csv")
    llm, stat = restrict_to_sample(collect_llm(files, CFG["llm_model"], prompt_sha256()), sample)
    print(json.dumps(stat))
    errs = llm_errors(llm, sample, prompt_sha256())
    if errs:
        raise SystemExit("LLM outputs are invalid, nothing written: " + "; ".join(errs))
    out.parent.mkdir(parents=True, exist_ok=True)
    llm.to_csv(out, index=False)
    print(json.dumps({"written": str(out.relative_to(config.ROOT)), "rows": len(llm), "batches": len(files)}))


def restrict_to_sample(llm: pd.DataFrame, sample: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """Rows of the current sample only. collect_llm sorts by (repo, number) and keeps file order within a PR, so
    the last duplicate is the latest batch file."""
    want = {(r, int(n)) for r, n in zip(sample["repo"], sample["number"], strict=True)}
    in_sample = pd.Series(
        [(r, int(n)) in want for r, n in zip(llm["repo"], llm["number"], strict=True)], index=llm.index
    )
    kept = llm[in_sample]
    dedup = kept.drop_duplicates(["repo", "number"], keep="last")
    stat = {
        "raw_rows": len(llm),
        "skipped_not_sampled": int((~in_sample).sum()),
        "superseded_duplicates": len(kept) - len(dedup),
    }
    missing = sorted(want - set(zip(dedup["repo"], dedup["number"].astype(int), strict=True)))
    if missing:
        raise SystemExit(f"{len(missing)} sampled PRs have no LLM row, e.g. {missing[0]}; code them first")
    return dedup.reset_index(drop=True), stat


def cmd_llm_check() -> None:
    llm = load_llm()
    print(
        json.dumps(
            {
                "rows": len(llm),
                "confidence": llm["confidence"].value_counts().to_dict(),
                "models": sorted(set(llm["model"])),
            }
        )
    )


# --- coding sheets -----------------------------------------------------------------------------------------------
CODING_DIR = D / "coding"
CODER_COLS = ["primary_code", "secondary_code", "build_error_type", "new_code", "note"]
LLM_VIEW = ("llm_primary", "llm_secondary", "llm_confidence", "llm_rationale", "llm_evidence_quote")
SHEET_COLS = {  # column -> (header, width)
    "pr_url": ("PR (click to open)", 44),
    "agent": ("Agent", 12),
    "outcome": ("Outcome", 10),
    "review_decision": ("REVIEW DECISION (agree / override)", 18),
    "primary_code": ("PRIMARY CODE", 30),
    "secondary_code": ("Secondary code", 30),
    "build_error_type": ("Build error type", 30),
    "new_code": ("New code (inductive)", 24),
    "note": ("Note", 40),
    "llm_primary": ("LLM primary code", 28),
    "llm_secondary": ("LLM secondary code", 28),
    "llm_confidence": ("LLM confidence", 11),
    "llm_rationale": ("LLM rationale", 60),
    "llm_evidence_quote": ("LLM evidence quote", 50),
    **{k: (label, width) for k, label, width in EVIDENCE_FIELDS},
}
FONT = "Arial"
INPUT_FILL = PatternFill("solid", start_color="FFFF00")
HEAD_FILL = PatternFill("solid", start_color="D9D9D9")
THIN = Border(bottom=Side(style="thin", color="BFBFBF"))
SHEET_PREFIXES = {"validation": "coding", "review": "review", "human": "human"}
PHASES = tuple(SHEET_PREFIXES)


def input_cols(phase: str) -> tuple[str, ...]:
    return (("review_decision",) if phase == "review" else ()) + tuple(CODER_COLS)


def sheet_columns(phase: str) -> list[str]:
    llm = list(LLM_VIEW) if phase == "review" else []  # validation and full human coding are blind
    return ["pr_url", "agent", "outcome", *input_cols(phase), *llm, *(k for k, _, _ in EVIDENCE_FIELDS)]


def csv_columns(phase: str) -> list[str]:
    llm = list(LLM_VIEW) if phase == "review" else []
    return ["pr_url", "repo", "number", "agent", "outcome", *llm, *input_cols(phase)]


def _csv(coder: str, phase: str = "validation") -> Path:
    return CODING_DIR / f"{SHEET_PREFIXES[phase]}_{coder}.csv"


def coder_rows(coder: str, phase: str = "validation") -> pd.DataFrame:
    s = pd.read_csv(D / "rq2_sample.csv")
    ev = pd.read_csv(D / "rq2_evidence_index.csv") if (D / "rq2_evidence_index.csv").exists() else None
    if ev is None:
        raise SystemExit("run `make analysis-rq2-evidence` first (rq2_evidence_index.csv is missing)")
    if phase == "validation":
        asg = _optional(D / "rq2_assignment.csv")
        if asg is None:
            raise SystemExit("run `make analysis-rq2-assign` first (rq2_assignment.csv is missing)")
        mine = asg[(asg["role"] == "validation") & (asg["validator"] == coder)][["repo", "number"]]
    elif phase == "human":
        asg = read_codes(D / "rq2_human_assignment.csv")
        mine = asg[asg["coder"] == coder][["repo", "number"]]
    else:
        rv = _optional(D / "rq2_review_assignment.csv")
        if rv is None:
            raise SystemExit("rq2_review_assignment.csv is missing (run `sheets --phase review` first)")
        mine = rv[rv["reviewer"] == coder][["repo", "number"]]
        llm = load_llm().rename(
            columns={
                "primary_code": "llm_primary", "secondary_code": "llm_secondary", "confidence": "llm_confidence",
                "rationale": "llm_rationale", "evidence_quote": "llm_evidence_quote",
            }
        )[["repo", "number", *LLM_VIEW]]  # fmt: skip
        mine = mine.merge(llm, on=["repo", "number"])
    m = s.merge(mine, on=["repo", "number"]).merge(ev, on=["repo", "number"], how="left")
    m = m.sort_values(["repo", "number"]).reset_index(drop=True)
    flags = [c for c in m.columns if c.startswith("src_")]
    m["evidence_summary"] = [evidence_summary(r) for _, r in m[flags].iterrows()] if flags else ""
    for c in input_cols(phase):
        m[c] = ""
    return m


def export_sheet(coder: str, phase: str = "validation", force: bool = False) -> Path | None:
    """Write the canonical CSV and the .xlsx editing surface of one coder and phase; never overwrite an existing
    .xlsx or a CSV that already holds codes."""
    CODING_DIR.mkdir(parents=True, exist_ok=True)
    out = _csv(coder, phase).with_suffix(".xlsx")
    if out.exists() and not force:
        return None
    df = coder_rows(coder, phase)
    keep = sheet_columns(phase)
    inputs = input_cols(phase)
    if not _csv(coder, phase).exists() or force:
        df[csv_columns(phase)].to_csv(_csv(coder, phase), index=False)
    wb = Workbook()
    ws = wb.active
    ws.title = "Coding"
    cs = wb.create_sheet("Codes")
    lists = {"A": CODES, "B": BUILD_ERROR_TYPES, "C": REVIEW_DECISIONS}
    cs["A1"], cs["B1"], cs["C1"] = "Code", "Build error type", "Review decision"
    for col, vals in lists.items():
        for i, v in enumerate(vals, 2):
            cs[f"{col}{i}"] = v
    for col in lists:
        cs.column_dimensions[col].width = 34
    for j, c in enumerate(keep, 1):
        h = ws.cell(row=1, column=j, value=SHEET_COLS[c][0])
        h.font = Font(name=FONT, bold=True)
        h.fill = INPUT_FILL if c in inputs else HEAD_FILL
        h.alignment = Alignment(wrap_text=True, vertical="center")
        ws.column_dimensions[get_column_letter(j)].width = SHEET_COLS[c][1]
    for i, row in enumerate(df.to_dict("records"), 2):
        view = evidence_view(row)
        for j, c in enumerate(keep, 1):
            v = view[c] if c in view else row.get(c, "")
            v = "" if _blank(v) else v
            cell = ws.cell(row=i, column=j, value=v)
            if isinstance(v, str) and v.startswith("="):
                cell.data_type = "s"  # evidence text such as "== run ..." is text, not an Excel formula
            cell.font = Font(name=FONT)
            cell.alignment = Alignment(vertical="top", wrap_text=c != "pr_url")
            cell.border = THIN
            if c == "pr_url":
                cell.hyperlink = v
                cell.font = Font(name=FONT, color="0563C1", underline="single")
            if c in inputs:
                cell.fill = INPUT_FILL
    last = len(df) + 1
    col = {c: get_column_letter(keep.index(c) + 1) for c in inputs}
    checks = [
        ("primary_code", f"Codes!$A$2:$A${len(CODES) + 1}", "Pick a code from the list."),
        ("secondary_code", f"Codes!$A$2:$A${len(CODES) + 1}", "Pick a code from the list."),
        ("build_error_type", f"Codes!$B$2:$B${len(BUILD_ERROR_TYPES) + 1}", "Pick a build error type."),
    ]
    if phase == "review":
        checks.append(("review_decision", f"Codes!$C$2:$C${len(REVIEW_DECISIONS) + 1}", "agree or override."))
    for c, rng, msg in checks:
        dv = DataValidation(
            type="list",
            formula1=rng,
            allow_blank=True,
            showErrorMessage=True,
            errorTitle="Invalid",
            error=msg,
        )
        ws.add_data_validation(dv)
        dv.add(f"{col[c]}2:{col[c]}{last}")
    ws.cell(row=1, column=keep.index("primary_code") + 1).comment = Comment(
        "One code per PR here; a second code goes in 'Secondary code'. Unknown reason: no_evidence.", "rq2"
    )
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(keep))}{last}"
    ws.row_dimensions[1].height = 32
    g = wb.create_sheet("How to fill")
    if phase != "review":
        kind = "validation" if phase == "validation" else "full human coding"
        lines = [
            f"RQ2 {kind} sheet, coder {coder}. Edit only the yellow columns on the 'Coding' sheet.",
            "These PRs are yours alone. Code them blind: the LLM's codes are deliberately not shown and must not be looked up.",
            "PRIMARY CODE and Secondary code: drop-down from the 'Codes' sheet (see docs/tasks/full/RQ2_CODING_GUIDE.md).",
            "Build error type: optional, the DevOps-Gym build error type behind a DevOps-Gym code.",
            "New code: free text for a reason that fits no existing code (inductive); leave the primary code empty then.",
            "no_evidence only for a reviewed PR where no reason is identifiable. Explain in Note when unsure.",
            f"Save as .xlsx, then run:  make analysis-rq2-sheets-{phase}   (copies the codes into the CSV; the .xlsx is never overwritten).",
        ]
    else:
        lines = [
            f"RQ2 review sheet, coder {coder}. The LLM's code, confidence, rationale and quote are shown (grey columns).",
            "Decide from the evidence columns, not from the LLM's rationale alone. Open the PR link when the sheet text is not enough.",
            "REVIEW DECISION: agree = the LLM's primary code is right (leave the yellow code columns empty);",
            "override = it is wrong: fill PRIMARY CODE (and Secondary code / Build error type / New code / Note as needed).",
            "Save as .xlsx, then run:  make analysis-rq2-sheets-review   (copies the decisions into the CSV; the .xlsx is never overwritten).",
        ]
    for r, t in enumerate(lines, 1):
        g.cell(row=r, column=1, value=t).font = Font(name=FONT, bold=(r == 1))
    g.column_dimensions["A"].width = 120
    wb.save(out)
    return out


def import_sheet(coder: str, phase: str = "validation") -> dict | None:
    """Copy the coder columns from the .xlsx into the CSV by pr_url. Returns counts, None without a sheet."""
    src = _csv(coder, phase).with_suffix(".xlsx")
    if not src.exists():
        return None
    inputs = input_cols(phase)
    wb = load_workbook(src, data_only=True, read_only=True)
    rows = list(wb["Coding"].iter_rows(values_only=True))
    head = list(rows[0])
    idx = {c: head.index(SHEET_COLS[c][0]) for c in ("pr_url", *inputs)}
    got = {}
    for r in rows[1:]:
        if r[idx["pr_url"]]:
            got[r[idx["pr_url"]]] = {c: str(r[idx[c]] or "").strip() for c in inputs}
    df = pd.read_csv(_csv(coder, phase), dtype=str).fillna("")
    unknown = sorted(set(got) - set(df["pr_url"]))
    if unknown:
        raise SystemExit(f"{src.name}: PR URLs not in {_csv(coder, phase).name}: {unknown[:3]}")
    for c in ("primary_code", "secondary_code"):
        bad = sorted({v[c] for v in got.values() if v[c] and v[c] not in CODES})
        if bad:
            raise SystemExit(f"{src.name}: invalid {c} values {bad}")
    bad = sorted(
        {
            v["build_error_type"]
            for v in got.values()
            if v["build_error_type"] and v["build_error_type"] not in BUILD_ERROR_TYPES
        }
    )
    if bad:
        raise SystemExit(f"{src.name}: invalid build_error_type values {bad}")
    if phase == "review":
        bad = sorted(
            {
                v["review_decision"]
                for v in got.values()
                if v["review_decision"] not in ("", *REVIEW_DECISIONS)
            }
        )
        if bad:
            raise SystemExit(f"{src.name}: invalid review_decision values {bad}")
        for url, v in got.items():
            has_code = bool(v["primary_code"] or v["new_code"])
            if v["review_decision"] == "agree" and has_code:
                raise SystemExit(f"{src.name}: {url}: decision agree must not carry a code (use override)")
            if v["review_decision"] == "override" and not has_code:
                raise SystemExit(f"{src.name}: {url}: decision override needs a primary code or a new code")
            if v["review_decision"] == "" and has_code:
                raise SystemExit(f"{src.name}: {url}: a code is filled without a review decision")
    for c in inputs:
        df[c] = [got.get(u, {}).get(c, old) for u, old in zip(df["pr_url"], df[c], strict=True)]
    df.to_csv(_csv(coder, phase), index=False)
    done = (
        df["review_decision"].ne("")
        if phase == "review"
        else (df["primary_code"].ne("") | df["new_code"].ne(""))
    )
    return {"rows": len(df), "coded": int(done.sum())}


def cmd_sheets(phase: str, force: bool = False) -> None:
    if phase == "human":
        gate = D / "rq2_kappa.json"
        if not gate.exists() or json.loads(gate.read_text("utf-8"))["passed"] is not False:
            raise SystemExit("full human coding requires completed validation below the kappa threshold")
        out = D / "rq2_human_assignment.csv"
        if not out.exists():
            assign_human(read_codes(D / "rq2_assignment.csv")).to_csv(out, index=False)
    elif phase == "review":
        if not CFG["review_llm_only"]:
            raise SystemExit(
                "additional RQ2 human review is disabled (review_llm_only in configs/analysis.toml)"
            )
        out = D / "rq2_review_assignment.csv"
        if out.exists():
            print(f"{out.name} exists and is frozen, kept")
        else:
            asg = _optional(D / "rq2_assignment.csv")
            if asg is None:
                raise SystemExit("run `make analysis-rq2-assign` first")
            rv = assign_review(asg, load_llm())
            rv.to_csv(out, index=False)
            print(
                json.dumps(
                    {
                        "review_rows": len(rv),
                        "by_reason": rv["reason"].value_counts().to_dict(),
                        "by_reviewer": rv["reviewer"].value_counts().sort_index().to_dict(),
                    }
                )
            )
    for coder in humans():
        res = export_sheet(coder, phase, force=force)
        print(f"coder {coder} ({phase}): " + (f"wrote {res.name}" if res else "sheet exists, kept"))
        print(f"coder {coder} ({phase}): import {import_sheet(coder, phase)}")


# --- human vs LLM kappa, disagreements and adjudication ------------------------------------------------------------
def human_label(row) -> str:
    """Primary label of a human row: the code, or `new_code` when only an inductive code was proposed."""
    return row["primary_code"] or ("new_code" if row["new_code"] else "")


def load_validation() -> pd.DataFrame:
    """Human validation codes of all coders, one row per PR, with the validator in `validator`."""
    frames = []
    for c in humans():
        if _csv(c).exists():
            df = read_codes(_csv(c))
            df["validator"] = c
            frames.append(df)
    if not frames:
        return pd.DataFrame(
            columns=["repo", "number", "primary_code", "secondary_code", "new_code", "note", "validator"]
        )
    return pd.concat(frames, ignore_index=True)


def validation_abstentions(assignment: pd.DataFrame, val: pd.DataFrame) -> set[tuple[str, int]]:
    """Read documented blank decisions and verify that the assigned human still has no primary code."""
    path = D / "rq2_validation_abstentions.csv"
    rows = _optional(path)
    if rows is None:
        return set()
    if not {"repo", "number", "validator", "reason"} <= set(rows.columns):
        raise SystemExit(f"{path.name}: repo, number, validator and reason are required")
    keys = ["repo", "number", "validator"]
    if rows.duplicated(["repo", "number"]).any() or rows["reason"].str.strip().eq("").any():
        raise SystemExit(f"{path.name}: each abstention must have a unique PR and a reason")
    declared = set(rows[keys].itertuples(index=False, name=None))
    assigned = set(
        assignment.loc[assignment["role"] == "validation", keys].itertuples(index=False, name=None)
    )
    no_code = val["primary_code"].eq("") & val["new_code"].eq("")
    blank = set(val.loc[no_code, keys].itertuples(index=False, name=None))
    if not declared <= (assigned & blank):
        raise SystemExit(f"{path.name}: abstentions must match blank decisions from the assigned validator")
    return {(repo, number) for repo, number, _ in declared}


def validation_pairs(val: pd.DataFrame, llm: pd.DataFrame) -> pd.DataFrame:
    m = val.merge(
        llm[["repo", "number", "primary_code", "secondary_code"]],
        on=["repo", "number"],
        suffixes=("_h", "_l"),
    )
    m["label_h"] = [
        human_label({"primary_code": p, "new_code": n})
        for p, n in zip(m["primary_code_h"], m["new_code"], strict=True)
    ]
    return m[m["label_h"] != ""].reset_index(drop=True)


def kappa_report(val: pd.DataFrame, llm: pd.DataFrame, n_validation: int, n_abstained: int = 0) -> dict:
    """Human vs LLM on the validation rows: overall kappa on the primary code (decision rule), plus per human coder
    and per code (presence among primary/secondary), both informational."""
    m = validation_pairs(val, llm)
    n = len(m)
    out: dict = {
        "n_validation": n_validation, "n_pairs": n, "n_abstained": n_abstained,
        "kappa_min": CFG["kappa_min"], "complete": n > 0 and n + n_abstained == n_validation,
        "overall": None, "per_human": {}, "per_code": {}, "passed": None,
    }  # fmt: skip
    if n == 0:
        return out
    out["overall"] = cohen_kappa(m["label_h"].tolist(), m["primary_code_l"].tolist())
    out["percent_agreement_primary"] = float(100 * (m["label_h"] == m["primary_code_l"]).mean())
    for h in humans():
        sub = m[m["validator"] == h]
        out["per_human"][h] = {
            "n": len(sub),
            "kappa": cohen_kappa(sub["label_h"].tolist(), sub["primary_code_l"].tolist())
            if len(sub)
            else None,
            "percent_agreement": float(100 * (sub["label_h"] == sub["primary_code_l"]).mean())
            if len(sub)
            else None,
        }
    sets_h = [{c for c in (r.primary_code_h, r.secondary_code_h) if c} for r in m.itertuples()]
    sets_l = [{c for c in (r.primary_code_l, r.secondary_code_l) if c} for r in m.itertuples()]
    for code in CODES:
        ih, il = [code in s for s in sets_h], [code in s for s in sets_l]
        out["per_code"][code] = {
            "n_human": sum(ih),
            "n_llm": sum(il),
            "kappa": cohen_kappa(ih, il) if (any(ih) or any(il)) else None,
        }
    if out["complete"]:
        out["passed"] = bool(out["overall"] is not None and out["overall"] >= CFG["kappa_min"])
    return out


def disagreements(val: pd.DataFrame, llm: pd.DataFrame) -> pd.DataFrame:
    """Validation rows where the human primary code differs from the LLM's, with the rotating adjudicator."""
    m = validation_pairs(val, llm)
    rows = []
    for r in m.itertuples():
        if r.label_h != r.primary_code_l:
            rows.append(
                {
                    "repo": r.repo, "number": r.number, "validator": r.validator, "adjudicator": adjudicator_for(r.validator),
                    "human_primary": r.label_h, "human_secondary": r.secondary_code_h, "human_new_code": r.new_code,
                    "human_note": r.note, "llm_primary": r.primary_code_l, "llm_secondary": r.secondary_code_l,
                }
            )  # fmt: skip
    return pd.DataFrame(rows)


def cmd_kappa() -> None:
    llm = load_llm()
    asg = _optional(D / "rq2_assignment.csv")
    if asg is None:
        raise SystemExit("run `make analysis-rq2-assign` first")
    val = load_validation()
    abstained = validation_abstentions(asg, val)
    rep = kappa_report(val, llm, int((asg["role"] == "validation").sum()), len(abstained))
    dis = disagreements(val, llm)
    dis.to_csv(D / "rq2_disagreements.csv", index=False)
    adj = D / "rq2_adjudication.csv"
    note = None
    if (
        rep["passed"] is True and len(dis) and not adj.exists()
    ):  # template for the adjudicators; never overwritten
        sample = pd.read_csv(D / "rq2_sample.csv")[["repo", "number", "pr_url"]]
        t = dis.merge(sample, on=["repo", "number"])
        t = t[
            [
                "repo",
                "number",
                "pr_url",
                "validator",
                "adjudicator",
                "human_primary",
                "human_secondary",
                "human_new_code",
                "human_note",
                "llm_primary",
                "llm_secondary",
            ]
        ]
        t.assign(final_primary="", final_secondary="", final_new_code="", note="").to_csv(adj, index=False)
    elif not rep["complete"]:
        note = f"validation incomplete ({rep['n_pairs']} of {rep['n_validation']}): adjudication template not written yet"
    rep["disagreements"] = len(dis)
    (D / "rq2_kappa.json").write_text(json.dumps(rep, indent=2) + "\n", "utf-8")
    print(json.dumps({k: rep[k] for k in ("n_pairs", "overall", "passed", "disagreements")}))
    if note:
        print(note)
    if rep["passed"] is False:
        print(f"kappa {rep['overall']:.2f} < {rep['kappa_min']}: the study falls back to full human coding")


# --- final codes, summary, report, table ----------------------------------------------------------------------
FINAL_SOURCES = ("adjudicated", "validation_agreed", "review_override", "review_agree", "llm_accepted")


def wilson_ci(k: int, n: int, z: float | None = None) -> tuple[float, float] | None:
    """Wilson score interval (in percent) for k successes of n."""
    if n == 0:
        return None
    z = z or CFG["z"]
    p = k / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return 100 * max(0.0, centre - half), 100 * min(1.0, centre + half)


def resolve_final(sample, assignment, llm, review_assignment, val, rev, adj, abstained=()) -> pd.DataFrame:
    """Final primary/secondary code per sampled PR with its source; precedence: adjudicated (validation
    disagreement) > validation agreed > review override > review agree > LLM accepted. Anything else is pending_*."""

    def idx(df, cols=("repo", "number")):
        return (
            {}
            if df is None or not len(df)
            else {(r["repo"], int(r["number"])): r for r in df.to_dict("records")}
        )

    asg, L, rva, V, RV, AD = idx(assignment), idx(llm), idx(review_assignment), idx(val), idx(rev), idx(adj)
    rows = []
    for r in sample.itertuples():
        k = (r.repo, int(r.number))
        base = {"pr_url": r.pr_url, "repo": r.repo, "number": k[1], "agent": r.agent, "outcome": r.outcome}
        out = {
            "primary": "",
            "secondary": "",
            "new_code": "",
            "source": "",
            "review_reason": "",
            "llm_confidence": "",
        }

        def done(source, primary, secondary="", new_code="", out=out):
            out.update(primary=primary, secondary=secondary, new_code=new_code, source=source)

        if k in abstained:
            out["source"] = "validation_abstained"
        elif k not in asg:
            out["source"] = "pending_assignment"
        elif k not in L:
            out["source"] = "pending_llm"
        else:
            lm = L[k]
            out["llm_confidence"] = lm["confidence"]
            if asg[k]["role"] == "validation":
                h = V.get(k)
                lab = human_label(h) if h else ""
                if not lab:
                    out["source"] = "pending_validation"
                elif lab != lm["primary_code"]:
                    d = AD.get(k)
                    new_code = d.get("final_new_code", "") if d else ""
                    if d and (d["final_primary"] or new_code):
                        done("adjudicated", d["final_primary"] or "new_code", d["final_secondary"], new_code)
                    else:
                        out["source"] = "pending_adjudication"
                else:
                    done("validation_agreed", lab, h["secondary_code"], h["new_code"])
            elif review_assignment is None:
                out["source"] = "pending_review_assignment"
            elif k not in rva:
                done("llm_accepted", lm["primary_code"], lm["secondary_code"])
            else:
                out["review_reason"] = rva[k]["reason"]
                v = RV.get(k)
                dec = v["review_decision"] if v else ""
                if dec == "agree":
                    done("review_agree", lm["primary_code"], lm["secondary_code"])
                elif dec == "override":
                    done("review_override", human_label(v), v["secondary_code"], v["new_code"])
                else:
                    out["source"] = "pending_review"
        rows.append({**base, **out})
    return pd.DataFrame(rows)


def final_codes() -> pd.DataFrame:
    sample = pd.read_csv(D / "rq2_sample.csv")
    llm = load_llm(required=False)
    review_assignment = pd.DataFrame()
    rev = []
    if CFG["review_llm_only"]:
        review_assignment = _optional(D / "rq2_review_assignment.csv")
        rev = [read_codes(_csv(c, "review")) for c in humans() if _csv(c, "review").exists()]
    adj = _optional(D / "rq2_adjudication.csv")
    if adj is not None and (bad := sorted({v for v in adj["final_primary"] if v and v not in CODES})):
        raise SystemExit(f"rq2_adjudication.csv: invalid final_primary values {bad}")
    if (
        adj is not None
        and "final_new_code" in adj
        and (adj["final_primary"].ne("") & adj["final_new_code"].ne("")).any()
    ):
        raise SystemExit("rq2_adjudication.csv: use either final_primary or final_new_code per PR")
    asg = _optional(D / "rq2_assignment.csv")
    val = load_validation()
    abstained = validation_abstentions(asg, val) if asg is not None else set()
    return resolve_final(
        sample, asg, llm, review_assignment,
        val, pd.concat(rev, ignore_index=True) if rev else None, adj, abstained,
    )  # fmt: skip


def spot_check_stats(final: pd.DataFrame) -> dict:
    """Agreement of the human reviewer with the LLM on the spot-checked (non-low-confidence) rows."""
    sc = final[(final["review_reason"] == "spot_check")]
    done = sc[sc["source"].isin(("review_agree", "review_override"))]
    k = int((done["source"] == "review_agree").sum())
    ci = wilson_ci(k, len(done))
    return {
        "n_assigned": len(sc), "n_reviewed": len(done), "n_agree": k, "n_override": len(done) - k,
        "agreement_pct": share(k, len(done)), "ci95_low_pct": ci[0] if ci else None, "ci95_high_pct": ci[1] if ci else None,
    }  # fmt: skip


def share(n: int, total: int) -> float | None:
    return 100 * n / total if total else None


def build_summary(
    final: pd.DataFrame, evidence: pd.DataFrame | None, sampling: dict, kappa: dict | None
) -> dict:
    coded = final[final["source"].isin(FINAL_SOURCES)]
    n = len(coded)
    n_abstained = int(final["source"].eq("validation_abstained").sum())
    s: dict = {
        "sampling": sampling,
        "coding": {
            "sample_n": len(final),
            "coded_n": n,
            "abstained_n": n_abstained,
            "source_counts": {k: int(v) for k, v in final["source"].value_counts().items()},
            "complete": n + n_abstained == len(final) and n > 0,
        },
        "kappa": kappa,
        "spot_check": spot_check_stats(final),
        "review": {
            "low_confidence_assigned": int((final["review_reason"] == "low_confidence").sum()),
            "spot_check_assigned": int((final["review_reason"] == "spot_check").sum()),
        },
        "llm_confidence_counts": {
            k: int(v)
            for k, v in final[final["llm_confidence"] != ""]["llm_confidence"].value_counts().items()
        },
        "table": {},
    }
    if n:
        t = {}
        for code in (*CODES, "new_code"):
            row = {o: int(((coded["primary"] == code) & (coded["outcome"] == o)).sum()) for o in OUTCOMES}
            row["total"] = sum(row.values())
            if row["total"]:
                t[code] = row
        s["table"] = t
        tot = {o: int((coded["outcome"] == o).sum()) for o in OUTCOMES}
        tot["total"] = n
        s["table_totals"] = tot
        cats = {"devops_gym": 0, "field_only": 0, "no_evidence": 0, "inductive": 0}
        for code, row in t.items():
            cats[category(code)] += row["total"]
        s["category_counts"] = cats
        s["category_share_pct"] = {k: share(v, n) for k, v in cats.items()}
        by_cat_outcome = {k: {o: 0 for o in OUTCOMES} for k in cats}
        for code, row in t.items():
            for o in OUTCOMES:
                by_cat_outcome[category(code)][o] += row[o]
        s["category_by_outcome"] = by_cat_outcome
        s["category_by_outcome_pct"] = {
            k: {o: share(v[o], tot[o]) for o in OUTCOMES} | {"total": share(sum(v.values()), n)}
            for k, v in by_cat_outcome.items()
        }
        s["table_pct"] = {
            code: {o: share(row[o], tot[o]) for o in OUTCOMES} | {"total": share(row["total"], n)}
            for code, row in t.items()
        }
        sec = Counter(c for c in coded["secondary"] if c)
        s["secondary_code_counts"] = dict(sec)
        s["by_agent"] = {a: int(v) for a, v in coded["agent"].value_counts().items()}
    if evidence is not None and len(evidence):
        ne = len(evidence)
        s["evidence"] = {
            "n": ne,
            "origin_graphql": int((evidence["evidence_origin"] == "graphql").sum()),
            "origin_raw_collection": int((evidence["evidence_origin"] == "raw_collection").sum()),
            **{
                f"with_{c[4:]}": int(evidence[c].astype(bool).sum())
                for c in evidence.columns
                if c.startswith("src_")
            },
            "with_any_evidence": int(evidence["evidence_any"].astype(bool).sum()),
            "share_with_log_pct": share(int(evidence["src_ci_log"].astype(bool).sum()), ne),
            "share_with_any_evidence_pct": share(int(evidence["evidence_any"].astype(bool).sum()), ne),
        }
    return s


def fmt(v, nd: int = 1) -> str:
    return NA if v is None else f"{v:.{nd}f}"


def write_outputs(s: dict, counts: dict) -> None:
    R.mkdir(parents=True, exist_ok=True)
    coded_n = s["coding"]["coded_n"]
    samp = s["sampling"]
    k = s.get("kappa") or {}
    ev = s.get("evidence")
    md = [
        "# RQ2: reasons for rejecting or revising agent build/CI PRs",
        "",
        "Generated by `analysis/rq2.py` from `data/analysis/rq2/` (frozen sample, evidence index, coder sheets).",
        "",
        "## Population and sample",
        "",
        f"- APRs in the RQ1 analysis set: {counts['apr_analysis_set']}; rejected (closed unmerged): {counts['rejected']}; revised (merged with CHANGES_REQUESTED or a follow-up commit touching build/CI): {counts['revised']} ({counts['revised_by_changes_requested']} by review, {counts['revised_by_buildci_followup']} by build/CI follow-up, {counts['revised_by_both']} by both); merged without revision (not in RQ2): {counts['merged_clean']}.",
        f"- Cochran n0 = {samp['cochran_n0']:.1f} ({s['params']['confidence_pct']}% confidence, {s['params']['margin_pct']}% margin); with finite-population correction the sample is {samp['sample_n']} of {samp['population_n']} PRs"
        + (" (whole population)." if samp["take_all"] else "."),
        f"- Validation subset (seeded calibration share, coded blind by the human coders and compared with the LLM): {samp.get('calibration_n', 0)} PRs.",
        "",
    ]
    if ev:
        md += [
            "## Evidence",
            "",
            f"- Sampled PRs with an evidence record: {ev['n']} ({ev['origin_graphql']} from live GraphQL, {ev['origin_raw_collection']} from the collection records only).",
            f"- With reviewer or maintainer discussion: {ev['with_review_discussion']}; with CHANGES_REQUESTED: {ev['with_changes_requested']}; with follow-up commits: {ev['with_followup_commits']}; with failed checks: {ev['with_failed_checks']}; with check annotations: {ev['with_annotations']}.",
            f"- With archived CI-log evidence: {ev['with_ci_log']} ({fmt(ev['share_with_log_pct'])}%). With any evidence besides the description: {ev['with_any_evidence']} ({fmt(ev['share_with_any_evidence_pct'])}%).",
            "",
        ]
    md += ["## Coding method and agreement (LLM-assisted coding with human validation)", ""]
    md += [
        f"- The LLM coder (`{s['params']['llm_model']}`) coded every sampled PR from its evidence packet. Humans coded the validation subset blind, and a different human resolves each disagreement.",
    ]
    if k.get("n_pairs"):
        md += [
            f"- Cohen's kappa, human vs LLM (primary code, {k['n_pairs']} of {k['n_validation']} validation PRs coded): {fmt(k['overall'], 2)}; percent agreement {fmt(k['percent_agreement_primary'])}%; threshold {k['kappa_min']}: "
            + (
                "reached."
                if k["passed"]
                else (
                    "NOT reached."
                    if k["passed"] is False
                    else "not decidable until all validation PRs are coded."
                )
            ),
        ]
        if k.get("n_abstained"):
            md += [
                f"- Validators abstained on {k['n_abstained']} PRs because no code fit. These PRs are excluded from agreement and final reason counts."
            ]
        md += ["", "| Validator | PRs | kappa vs LLM | agreement % |", "|---|---|---|---|"]
        md += [
            f"| {h} | {v['n']} | {fmt(v['kappa'], 2)} | {fmt(v['percent_agreement'])} |"
            for h, v in k["per_human"].items()
        ]
        md += ["", "| Code (presence) | Human | LLM | kappa |", "|---|---|---|---|"]
        md += [
            f"| `{c}` | {v['n_human']} | {v['n_llm']} | {fmt(v['kappa'], 2)} |"
            for c, v in k["per_code"].items()
        ]
    else:
        md += [f"- {NA}: no validation PRs coded by a human yet."]
    sc = s["spot_check"]
    md += [""]
    if not s["params"]["review_llm_only"]:
        md += [
            "- Outside the validation subset, the analysis uses the LLM codes at every confidence level. Human–LLM agreement is measured on the validation subset."
        ]
    elif sc["n_reviewed"]:
        md += [
            f"- Spot-check of non-low-confidence LLM codes: {sc['n_agree']} of {sc['n_reviewed']} reviewed PRs agreed ({fmt(sc['agreement_pct'])}%; 95% Wilson CI {fmt(sc['ci95_low_pct'])} to {fmt(sc['ci95_high_pct'])}%); {sc['n_override']} overridden.",
        ]
    else:
        md += [
            f"- Spot-check agreement: {NA} (no spot-checked PR reviewed yet; {sc['n_assigned']} assigned)."
        ]
    if s["params"]["review_llm_only"]:
        md += [
            f"- Low-confidence LLM codes sent to human review: {s['review']['low_confidence_assigned']}; seeded spot-check PRs assigned: {s['review']['spot_check_assigned']}."
        ]
    md += [
        "- Coding status by source: "
        + (", ".join(f"{src} {n}" for src, n in s["coding"]["source_counts"].items()) or NA)
        + ".",
    ]
    md += ["", "## Reasons (final codes, primary code per PR)", ""]
    if coded_n and s["coding"]["complete"]:
        cs = s["category_share_pct"]
        md += [
            f"- Coded PRs: {coded_n} of {s['coding']['sample_n']}.",
            f"- Mapped to the three DevOps-Gym categories: {s['category_counts']['devops_gym']} ({fmt(cs['devops_gym'])}%); field-only reasons: {s['category_counts']['field_only']} ({fmt(cs['field_only'])}%); no evidence: {s['category_counts']['no_evidence']} ({fmt(cs['no_evidence'])}%); inductive new codes: {s['category_counts']['inductive']} ({fmt(cs['inductive'])}%).",
            "",
            "See `table_rq2.tex` (Table VI) for the split by outcome.",
        ]
    else:
        md += [
            f"{NA}: coding is not complete ({coded_n} of {s['coding']['sample_n']} PRs have a final code; sources {s['coding']['source_counts']})."
        ]
    md += [
        "",
        "## Notes and limitations",
        "",
        "- The RQ2 population is operationalised from the paper text; choices beyond it are described in the module docstring of `analysis/rq2.py`.",
        "- Percentages are shares of coded sample PRs. Allocation is proportional by agent and outcome, so the unweighted sample shares estimate the population shares.",
        "- Archived CI logs exist only for failed PR-triggered runs that were downloaded before GitHub expired the logs; other PRs rely on review text, follow-up commits and check-run annotations.",
        "- Observational data and qualitative judgement: codes depend on the evidence visible in the API records.",
    ]
    (R / "rq2_report.md").write_text("\n".join(md) + "\n", "utf-8")
    (R / "table_rq2.tex").write_text(table_tex(s), "utf-8")


def table_tex(s: dict) -> str:
    t, tot = s.get("table", {}), s.get("table_totals")

    def cell(n, denom):
        return f"{n} ({fmt(share(n, denom))}\\%)" if denom else NA

    def row(code, label, indent=True):
        r = t.get(code, {"rejected": 0, "revised": 0, "total": 0})
        cells = " & ".join(cell(r[o], tot[o]) if tot else NA for o in (*OUTCOMES, "total"))
        lead = "\\quad " if indent else ""
        return f"{lead}{label} & {cells} \\\\"

    def head(label, codes):
        vals = {o: sum(t.get(c, {}).get(o, 0) for c in codes) for o in (*OUTCOMES, "total")}
        cells = " & ".join(
            f"\\textbf{{{cell(vals[o], tot[o])}}}" if tot else NA for o in (*OUTCOMES, "total")
        )
        return f"\\textbf{{{label}}} & {cells} \\\\"

    lines = [head("DevOps-Gym Technical Failures", DEVOPS_GYM)]
    lines += [row(c, CODE_LABELS[c]) for c in DEVOPS_GYM]
    lines += ["\\midrule", head("Field-Only Reasons", FIELD_ONLY)]
    lines += [row(c, CODE_LABELS[c]) for c in FIELD_ONLY]
    lines += ["\\midrule", head("No Evidence", (NO_EVIDENCE,))]
    if "new_code" in t:
        lines += ["\\midrule", head("Inductive (new codes)", ("new_code",))]
    body = "\n".join(lines)
    n_r, n_v, n_t = (tot["rejected"], tot["revised"], tot["total"]) if tot else ("--", "--", "--")
    caption = "Reasons for Rejecting or Revising Agent Build/CI PRs (RQ2)"
    if not s["coding"]["complete"]:
        caption += " (provisional, coding in progress)"
    return f"""\\begin{{table}}[t]
\\centering
\\caption{{{caption}}}
\\label{{tab:rq2}}
\\renewcommand{{\\arraystretch}}{{1.08}}
\\setlength{{\\tabcolsep}}{{4pt}}
\\begin{{tabular}}{{@{{}}p{{3.9cm}}ccc@{{}}}}
\\toprule
\\textbf{{Category / Sub-code}} & \\textbf{{Rejected}} & \\textbf{{Revised}} & \\textbf{{Total}} \\\\
 & \\textbf{{$n$ (\\%)}} & \\textbf{{$n$ (\\%)}} & \\textbf{{$n$ (\\%)}} \\\\
 & \\textbf{{($N={n_r}$)}} & \\textbf{{($N={n_v}$)}} & \\textbf{{($N={n_t}$)}} \\\\
\\midrule
{body}
\\bottomrule
\\end{{tabular}}
\\end{{table}}
"""


def _abs_numbers(x):
    """Absolute values of every number of the summary (the report prints a minus sign as text, e.g. -0.05)."""
    if isinstance(x, dict):
        return [_abs_numbers(v) for v in x.values()]
    if isinstance(x, list):
        return [_abs_numbers(v) for v in x]
    return abs(x) if isinstance(x, int | float) and not isinstance(x, bool) else None


def cmd_report() -> None:
    sampling_full = json.loads((D / "rq2_sampling.json").read_text("utf-8"))
    counts = sampling_full.pop("counts")
    ev = pd.read_csv(D / "rq2_evidence_index.csv") if (D / "rq2_evidence_index.csv").exists() else None
    llm = load_llm(required=False)
    asg = _optional(D / "rq2_assignment.csv")
    kappa = None
    if llm is not None and asg is not None:
        val = load_validation()
        abstained = validation_abstentions(asg, val)
        kappa = kappa_report(val, llm, int((asg["role"] == "validation").sum()), len(abstained))
    if kappa and kappa["passed"] is False:
        raise SystemExit(
            f"validation kappa {kappa['overall']:.2f} < {kappa['kappa_min']}: LLM-assisted coding is not accepted; "
            "the study falls back to full human coding. Use `make analysis-rq2-sheets-human` to prepare or import "
            "the remaining assignments. No LLM-assisted report written."
        )
    final = final_codes()
    final.to_csv(D / "rq2_final_codes.csv", index=False)
    s = rq1._clean(build_summary(final, ev, sampling_full, kappa))
    s["population"] = counts
    s["params"] = {
        "confidence_pct": 95, "margin_pct": 5, "z": CFG["z"], "seed": config.SEED, "llm_model": CFG["llm_model"],
        "review_llm_only": CFG["review_llm_only"],
        "spot_check_share_pct": round(100 * CFG["spot_check_share"]) if CFG["review_llm_only"] else 0,
    }  # fmt: skip
    R.mkdir(parents=True, exist_ok=True)
    (R / "rq2_summary.json").write_text(json.dumps(s, indent=2) + "\n", "utf-8")
    write_outputs(s, counts)
    for name in ("rq2_report.md", "table_rq2.tex"):
        missing = rq1.unexplained_numbers({"s": s, "abs": _abs_numbers(s)}, (R / name).read_text("utf-8"))
        if missing:
            raise SystemExit(f"numbers in {name} missing from rq2_summary.json: {missing}")
    print(json.dumps({"coding": s["coding"], "population": counts}))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument(
        "step",
        choices=[
            "sample",
            "repair-sample",
            "recode-list",
            "evidence",
            "assign",
            "diffs",
            "packets",
            "llm-batches",
            "llm-collect",
            "llm-check",
            "sheets",
            "kappa",
            "report",
        ],
    )
    ap.add_argument("--old-packets", help="recode-list: directory with the packets before the regeneration")
    ap.add_argument("--phase", choices=PHASES, help="sheets: validation, LLM review or full human coding")
    ap.add_argument(
        "--force",
        action="store_true",
        help="sample/assign/packets/llm-collect/sheets: overwrite existing files",
    )
    ap.add_argument(
        "--offline", action="store_true", help="evidence: use only the collection records (no API)"
    )
    ap.add_argument("--limit", type=int, help="evidence/diffs: first N sampled PRs or commits only (testing)")
    ap.add_argument("--refresh", action="store_true", help="evidence: refetch cached PRs")
    ap.add_argument(
        "--refresh-followups",
        action="store_true",
        help="evidence: recompute the follow-up lists of cached evidence from the collection (decision 8)",
    )
    ap.add_argument(
        "--rest-annotations",
        action="store_true",
        help="evidence: fetch check-run annotations via REST (only after the CI-log download has finished)",
    )
    a = ap.parse_args()
    if a.step == "sample":
        cmd_sample(a.force)
    elif a.step == "repair-sample":
        cmd_repair_sample()
    elif a.step == "recode-list":
        if not a.old_packets:
            raise SystemExit("recode-list needs --old-packets DIR (packets before the regeneration)")
        cmd_recode_list(Path(a.old_packets))
    elif a.step == "evidence":
        cmd_evidence(
            fetch=not a.offline,
            limit=a.limit,
            rest_annotations=a.rest_annotations,
            refresh=a.refresh,
            refresh_followups_only=a.refresh_followups,
        )
    elif a.step == "diffs":
        cmd_diffs(limit=a.limit)
    elif a.step == "assign":
        cmd_assign(a.force)
    elif a.step == "packets":
        cmd_packets(a.force, a.limit)
    elif a.step == "llm-batches":
        cmd_llm_batches(a.force)
    elif a.step == "llm-collect":
        cmd_llm_collect(a.force)
    elif a.step == "llm-check":
        cmd_llm_check()
    elif a.step == "sheets":
        if not a.phase:
            raise SystemExit("sheets needs --phase validation|review|human")
        cmd_sheets(a.phase, a.force)
    elif a.step == "kappa":
        cmd_kappa()
    else:
        cmd_report()


if __name__ == "__main__":
    main()
