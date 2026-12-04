# ruff: noqa: E501  (long report strings)
"""F0: compare a fresh mining-stage scan of ranks 1-300 with the numbers of the 3rd deliverable.

Usage: python -m agents_in_the_wild.mining.pilot_reproduction   (needs `make mining-classify` first)

Reference (course material, not tracked): .tmp/pilot-retry-2026-11-21/ with
  retry_summary.json                     -> verified_totals.combined_feasibility (the paper numbers)
  historical-corrected-repositories.csv  -> per-repository counts of the 298 repositories scanned on 2026-11-14
  merge-paths-added-prs.csv              -> PRs added by the merge-path fix (not in data/pilot/processed)
  {Azure__azure-sdk-for-go,cockroachdb__cockroach}.classified.csv -> live retry of the two timed-out repositories
The reference per-PR set of the 298 repositories is rebuilt as the in-scope PRs of data/pilot/processed/pr_classified
(2026-11-14, before the merge-path fix) plus merge-paths-added-prs.csv; the script checks that this rebuild
reproduces the historical total. Every number is computed here.
Output: reports/mining/pilot_reproduction.md
"""

from __future__ import annotations

import json

import pandas as pd

from agents_in_the_wild import config
from agents_in_the_wild.common.markdown import md_table

REF = config.ROOT / ".tmp" / "pilot-retry-2026-11-21"
LABELS = ["apr", "hpr", "mixed", "bot", "review_assistant"]
RETRIED = ["Azure/azure-sdk-for-go", "cockroachdb/cockroach"]
OUT = config.MINING_REPORTS / "pilot_reproduction.md"
MAX_RANK = 300


def load_reference():
    combined = json.loads((REF / "retry_summary.json").read_text())["verified_totals"]["combined_feasibility"]
    hist = pd.read_csv(REF / "historical-corrected-repositories.csv")
    rows = []
    for repo in RETRIED:
        d = pd.read_csv(REF / f"{repo.replace('/', '__')}.classified.csv", low_memory=False)
        ins = d[d["in_scope"].astype(str) == "True"]
        rec = {"repo": repo, "rank": int(d["rank"].iloc[0])}
        rec.update({lbl: int((ins["label"] == lbl).sum()) for lbl in LABELS})
        rec["eligible"] = rec["apr"] >= config.MIN_APR and rec["hpr"] >= config.MIN_HPR
        rows.append(rec)
    ref = pd.concat([hist[["repo", "rank", *LABELS, "eligible"]], pd.DataFrame(rows)], ignore_index=True)
    return combined, ref


def pr_key(df: pd.DataFrame) -> pd.Series:
    return df["repo"] + "#" + df["number"].astype(str)


def main() -> None:
    combined, ref = load_reference()
    summ = pd.read_csv(config.MINING_PROCESSED / "repo_summary.csv")
    scan_log = pd.read_csv(config.MINING_RAW / "scan_log.csv")
    prs = pd.read_csv(config.MINING_PROCESSED / "pr_classified.csv.gz", low_memory=False)
    s300, l300 = summ[summ["rank"] <= MAX_RANK], scan_log[scan_log["rank"] <= MAX_RANK]
    p300 = prs[prs["rank"] <= MAX_RANK]
    ins = p300[p300["in_scope"]]

    # --- 1. totals ---------------------------------------------------------------------------------------
    mine = {
        "build_ci": len(ins),
        **{lbl: int(s300[lbl].sum()) for lbl in LABELS},
        "eligible": int(s300["eligible"].sum()),
    }
    ref_tot = {
        "build_ci": combined["build_ci"],
        **{lbl: combined["labels"][lbl] for lbl in LABELS},
        "eligible": combined["eligible_repositories"],
    }
    tot = pd.DataFrame(
        [
            {
                "metric": k,
                "reference_2026-11": ref_tot[k],
                "rerun": mine[k],
                "diff": mine[k] - ref_tot[k],
                "diff_pct": round(100 * (mine[k] - ref_tot[k]) / ref_tot[k], 2),
            }
            for k in ref_tot
        ]
    )
    # reference internal consistency: the per-repository table must add up to the reference totals
    ref_sums = {lbl: int(ref[lbl].sum()) for lbl in LABELS}
    consistent = (
        all(ref_sums[lbl] == ref_tot[lbl] for lbl in LABELS)
        and int(ref["eligible"].sum()) == ref_tot["eligible"]
    )

    # --- 2. per repository ------------------------------------------------------------------------------
    m = s300.set_index("repo")[[*LABELS, "eligible"]]
    r = ref.set_index("repo")[[*LABELS, "eligible"]]
    both = r.add_suffix("_ref").join(m.add_suffix("_new"), how="outer")
    st = l300.assign(repo=l300["repo"]).set_index("repo")["status"]
    both["scan_status"] = st
    for c in [*LABELS]:
        both[f"d_{c}"] = both[f"{c}_new"].fillna(0) - both[f"{c}_ref"].fillna(0)
    both["d_total"] = both[[f"d_{c}" for c in LABELS]].sum(axis=1)
    both["abs_total"] = both["d_total"].abs()
    changed = both[(both[[f"d_{c}" for c in LABELS]] != 0).any(axis=1)]
    flips = both[both["eligible_ref"].fillna(False) != both["eligible_new"].fillna(False)]
    not_ok = l300[l300["status"] != "ok"][["rank", "repo", "status", "error"]]

    # --- 3. PR-level evidence ---------------------------------------------------------------------------
    pilot = pd.read_csv(config.PILOT_PROCESSED / "pr_classified.csv.gz", low_memory=False)
    pilot = pilot[pilot["rank"] <= MAX_RANK]
    added = pd.read_csv(REF / "merge-paths-added-prs.csv")
    ref_keys = set(pr_key(pilot[pilot["in_scope"]])) | set(added["repo"] + "#" + added["number"].astype(str))
    rebuild_ok = len(ref_keys) == 44908 + len(added) and len(ref_keys) == len(
        set(pr_key(pilot[pilot["in_scope"]]))
    ) + len(added)
    # repositories of the live retry are not in the 2026-11-14 pilot files: use their classified CSVs
    for repo in RETRIED:
        d = pd.read_csv(REF / f"{repo.replace('/', '__')}.classified.csv", low_memory=False)
        d = d[d["in_scope"].astype(str) == "True"]
        ref_keys |= set(pr_key(d))
    new_keys = set(pr_key(ins))
    only_ref, only_new = ref_keys - new_keys, new_keys - ref_keys
    allp = p300.assign(key=pr_key(p300)).set_index("key")
    pil = pilot.assign(key=pr_key(pilot)).set_index("key")

    def why_only_ref(k: str) -> str:
        if k in allp.index:
            return "now filtered: " + str(allp.loc[k, "removed_by"])
        return "PR ref no longer present in the repository"

    def why_only_new(k: str) -> str:
        if k not in pil.index:
            return "PR ref not in the 2026-11-14 pilot scan (new PR or ref)"
        return "was filtered in the 2026-11-14 pilot scan: " + str(pil.loc[k, "removed_by"])

    only_ref_why = pd.Series([why_only_ref(k) for k in sorted(only_ref)], dtype=str).value_counts()
    only_new_why = pd.Series([why_only_new(k) for k in sorted(only_new)], dtype=str).value_counts()
    # head SHA of PRs present on both sides in the pilot files: did the head move (force push)?
    common = pil.index.intersection(allp.index)
    moved = (pil.loc[common, "head_sha"] != allp.loc[common, "head_sha"]).sum()
    # PRs that left the scope because of date / open-state changes, by repository
    by_repo_only_ref = pd.Series([k.rsplit("#", 1)[0] for k in only_ref]).value_counts().head(10)
    by_repo_only_new = pd.Series([k.rsplit("#", 1)[0] for k in only_new]).value_counts().head(10)
    # label changes among PRs in scope on both sides, for repositories that have PR-level reference (pilot labels)
    pil_scope = set(pil.index[pil["in_scope"]])  # in scope in the 2026-11-14 pilot files (have a pilot label)
    both_keys = sorted(ref_keys & new_keys & pil_scope)
    lab_old = pil.loc[both_keys, "label"]
    lab_new = allp.loc[both_keys, "label"]
    relabel = pd.crosstab(lab_old.rename("pilot_2026-11-14"), lab_new.rename("rerun")).reset_index()
    n_relabel = int((lab_old != lab_new).sum())

    # --- report -------------------------------------------------------------------------------------------
    top = changed.sort_values("abs_total", ascending=False).head(15).reset_index()
    top = top[["repo", "scan_status", *[f"d_{c}" for c in ["apr", "hpr", "mixed", "bot"]], "d_total"]].astype(
        {c: int for c in ["d_apr", "d_hpr", "d_mixed", "d_bot", "d_total"]}
    )
    lines = [
        "# F0 - pilot reproduction (ranks 1-300, mining-stage scan vs the 3rd-deliverable numbers)",
        "",
        "Generated by `python -m agents_in_the_wild.mining.pilot_reproduction`; all numbers are computed from files.",
        f"Reference: `.tmp/pilot-retry-2026-11-21/retry_summary.json` (`verified_totals.combined_feasibility`, scans of "
        f"{combined['original_scan_date']} and {combined['live_retry_date']}). Re-run: current code "
        f"(merge-path fix of 279a55b), scan_log of `data/mining/raw/scan_log.csv`.",
        "",
        "## 1. Totals",
        "",
        md_table(tot),
        "",
        f"Reference table self-check (per-repository reference sums equal the reference totals): **{consistent}**.",
        f"Ranks 1-{MAX_RANK}: {len(l300)} repositories attempted, {int((l300['status'] == 'ok').sum())} ok.",
        "",
        "Scan failures in the rerun:",
        "",
        md_table(not_ok) if len(not_ok) else "none",
        "",
        "## 2. Per repository",
        "",
        f"- repositories with any label-count difference: {len(changed)} of {len(both)}",
        f"- repositories whose eligibility flipped: {len(flips)} "
        f"({int(((flips['eligible_new'] == True) & (flips['eligible_ref'] == False)).sum())} became eligible, "  # noqa: E712
        f"{int(((flips['eligible_new'] == False) & (flips['eligible_ref'] == True)).sum())} lost eligibility)",  # noqa: E712
        f"- net difference over repositories (sum of differences): {int(both['d_total'].sum())}; "
        f"gross increase {int(both['d_total'].clip(lower=0).sum())}, gross decrease {int(both['d_total'].clip(upper=0).sum())}",
        f"- net difference split: repositories not scanned ok in the rerun {int(both.loc[both['scan_status'] != 'ok', 'd_total'].sum())} "
        f"({', '.join(both.index[both['scan_status'] != 'ok'])}); repositories scanned ok "
        f"{int(both.loc[both['scan_status'] == 'ok', 'd_total'].sum())} "
        f"(apr {int(both.loc[both['scan_status'] == 'ok', 'd_apr'].sum())}, hpr {int(both.loc[both['scan_status'] == 'ok', 'd_hpr'].sum())}, "
        f"mixed {int(both.loc[both['scan_status'] == 'ok', 'd_mixed'].sum())}, bot {int(both.loc[both['scan_status'] == 'ok', 'd_bot'].sum())})",
        f"- the 15 largest differences contribute {int(top['d_total'].abs().sum())} of "
        f"{int(changed['abs_total'].sum())} absolute label differences",
        "",
        md_table(top),
        "",
        "Eligibility flips:",
        "",
        md_table(
            flips.reset_index()[
                ["repo", "apr_ref", "hpr_ref", "apr_new", "hpr_new", "eligible_ref", "eligible_new"]
            ]
        )
        if len(flips)
        else "none",
        "",
        "## 3. Per PR (evidence for the causes)",
        "",
        "The reference PR set is rebuilt as in-scope PRs of `data/pilot/processed/pr_classified.csv.gz` "
        f"(2026-11-14, before the merge-path fix) + `merge-paths-added-prs.csv` ({len(added):,} PRs) + the two live-retry "
        f"CSVs. Rebuild consistent with the historical total (44,908 + added): **{rebuild_ok}**. "
        f"Reference PR set {len(ref_keys):,}; rerun in-scope set {len(new_keys):,}; "
        f"in both {len(ref_keys & new_keys):,}.",
        "",
        f"PRs in scope only in the reference ({len(only_ref):,}), by reason found in the rerun:",
        "",
        md_table(only_ref_why.rename_axis("reason").reset_index(name="prs")) if len(only_ref) else "none",
        "",
        f"PRs in scope only in the rerun ({len(only_new):,}), by reason found in the 2026-11-14 pilot scan:",
        "",
        md_table(only_new_why.rename_axis("reason").reset_index(name="prs")) if len(only_new) else "none",
        "",
        f"Head SHA differs for {int(moved):,} of {len(common):,} PRs present in both scans (force-push or rebased PR head).",
        f"Label differs for {n_relabel:,} of {len(both_keys):,} PRs in scope on both sides and in the 2026-11-14 pilot files "
        "(pilot labels of 2026-11-14 vs rerun):",
        "",
        md_table(relabel),
        "",
        "Repositories with most reference-only PRs:",
        "",
        md_table(by_repo_only_ref.rename_axis("repo").reset_index(name="prs")),
        "",
        "Repositories with most rerun-only PRs:",
        "",
        md_table(by_repo_only_new.rename_axis("repo").reset_index(name="prs")),
        "",
        "## Limitations",
        "",
        "The 2026-11 per-PR labels of the 298 historical repositories exist only as per-repository counts; the PR-level "
        "comparison therefore uses the 2026-11-14 pilot files (pre merge-path fix) and merge-paths-added-prs.csv for "
        "set membership, and the pilot labels for relabelling. Remote repositories can change without a visible "
        "trace in git (deleted refs, force pushes, reopened or merged PRs creating `refs/pull/N/merge`).",
        "",
    ]
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
