"""RQ2 pipeline on synthetic data: sample size, allocation, population, evidence, sheets, kappa, report."""
# ruff: noqa: E501

import json
import zipfile

import pandas as pd
import pytest
from openpyxl import load_workbook

from agents_in_the_wild.analysis import rq2


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    d = tmp_path / "rq2"
    monkeypatch.setattr(rq2, "D", d)
    monkeypatch.setattr(rq2, "CODING_DIR", d / "coding")
    monkeypatch.setattr(rq2, "R", tmp_path / "reports")
    monkeypatch.setattr(rq2, "API_DIR", tmp_path / "api")
    monkeypatch.setattr(rq2, "CI_RUNS", tmp_path / "ci_runs")
    monkeypatch.setattr(rq2, "CI_LOGS", tmp_path / "ci_logs")
    monkeypatch.setattr(rq2, "CI_INDEX", tmp_path / "ci_index.csv")
    d.mkdir()
    (tmp_path / "api").mkdir()
    (tmp_path / "ci_runs").mkdir()
    return tmp_path


def synthetic_prs(n_rejected=20, n_revised=10, n_clean=4):
    rows = []
    num = 0

    def add(group, merged, agent, bc=False):
        nonlocal num
        num += 1
        rows.append(
            {"repo": "o/r", "number": num, "pr_url": f"https://github.com/o/r/pull/{num}", "excluded_by": "",
             "label": group, "merged": merged, "agent_tool": agent, "buildci_changed_review": bc}
        )  # fmt: skip

    for i in range(n_rejected):
        add("apr", False, "copilot" if i % 2 else "claude_code")
    for i in range(n_revised):
        add("apr", True, "copilot" if i % 2 else "claude_code", bc=True)
    for _ in range(n_clean):
        add("apr", True, "copilot")
    for _ in range(5):
        add("hpr", True, None)
    return pd.DataFrame(rows)


def test_cochran_formula_and_take_all():
    assert rq2.cochran_n(10**9) == 385  # 384.16 rounded up
    assert rq2.cochran_n(1000) == 278  # 384.16 / (1 + 383.16 / 1000) = 277.7
    assert rq2.cochran_n(100) == 80  # 384.16 / (1 + 383.16 / 100) = 79.5
    assert rq2.cochran_n(30) == 28  # 384.16 / (1 + 383.16 / 30) = 27.9
    assert rq2.cochran_n(0) == 0


def test_allocate_largest_remainder_and_floor():
    a = rq2.allocate({"x": 90, "y": 9, "z": 1}, 20)
    assert sum(a.values()) == 20 and a["z"] >= 1 and a["y"] >= 1
    assert a == {
        "x": 18,
        "y": 1,
        "z": 1,
    }  # quotas 18, 1.8, 0.2 -> floor 18,1,0 -> z floored to 1 -> trim x? see assert sum
    b = rq2.allocate({"x": 5, "y": 5}, 3)  # fewer draws than strata: largest strata first, deterministic
    assert sum(b.values()) == 3 and max(b.values()) == 1 or sum(b.values()) == 3
    assert rq2.allocate({"x": 2, "y": 3}, 99) == {"x": 2, "y": 3}  # never above the stratum size


def test_population_outcomes(dirs):
    pop, counts = rq2.build_population(synthetic_prs())
    assert counts["rejected"] == 20 and counts["revised"] == 10 and counts["merged_clean"] == 4
    assert counts["revised_by_buildci_followup"] == 10
    assert set(pop["outcome"]) == {"rejected", "revised"}


def test_changes_requested_from_raw_records(dirs):
    rec = {
        "number": 21,
        "pr": {"reviews": {"nodes": [{"state": "CHANGES_REQUESTED"}, {"state": "APPROVED"}]}},
    }
    (dirs / "api" / "o__r.jsonl").write_text(json.dumps(rec) + "\n")
    df = synthetic_prs(n_rejected=20, n_revised=0, n_clean=2)  # numbers 21, 22 are merged without revision
    pop, counts = rq2.build_population(df)
    assert counts["revised"] == 1 and counts["merged_clean"] == 1
    assert pop[pop["outcome"] == "revised"]["revised_basis"].iloc[0] == "changes_requested"


def test_sample_is_seeded_stratified_and_frozen(dirs):
    pop, _ = rq2.build_population(synthetic_prs(n_rejected=700, n_revised=300))
    s1, info = rq2.draw_sample(pop)
    s2, _ = rq2.draw_sample(pop)
    assert s1.equals(s2)  # seed 672 gives the same draw
    assert len(s1) == info["sample_n"] == rq2.cochran_n(1000)
    assert set(s1["agent"]) == {"copilot", "claude_code"}
    assert info["strata"]["copilot"]["by_outcome"]
    share_rej = (s1["outcome"] == "rejected").mean()
    assert abs(share_rej - 0.7) < 0.02
    assert s1["calibration"].sum() == -(-len(s1) // 5)  # ceil(20%)
    assert set(s1[~s1["calibration"]]["assigned_to"]) == {"A", "B"}
    assert set(s1[s1["calibration"]]["assigned_to"]) == {"A+B"}


def test_small_population_takes_all(dirs):
    pop, _ = rq2.build_population(synthetic_prs(n_rejected=5, n_revised=2, n_clean=0))
    s, info = rq2.draw_sample(pop)
    assert info["take_all"] and len(s) == len(pop)


def test_log_excerpt_caps_and_prefers_errors(tmp_path):
    z = tmp_path / "1.zip"
    body = "\n".join(["ok line"] * 30 + ["##[error]Process completed with exit code 2"] + ["more ok"] * 30
                     + ["go: cannot find module providing package x: fatal"])  # fmt: skip
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("0_build.txt", body)
        zf.writestr("build/system.txt", "error should be ignored")
    out = rq2.log_excerpt(z, max_lines=10)
    assert "##[error]Process completed" in out and "fatal" in out and "ignored" not in out
    assert out.index("##[error]") < out.index("fatal")
    assert len(out.splitlines()) <= 10


def graphql_pr():
    person = {"login": "maintainer", "__typename": "User"}
    return {
        "title": "Bump go",
        "body": "Generated by agent",
        "state": "CLOSED",
        "createdAt": "2026-03-01T00:00:00Z",
        "merged": False,
        "headRefOid": "abc123",
        "reviews": {"nodes": [{"state": "CHANGES_REQUESTED", "body": "wrong JDK", "author": person},
                              {"state": "COMMENTED", "body": "bot text", "author": {"login": "copilot", "__typename": "Bot"}}]},
        "reviewThreads": {"nodes": [{"path": "pom.xml", "line": 3, "isOutdated": False,
                                     "comments": {"nodes": [{"body": "use 21", "author": person}]}}]},
        "comments": {"nodes": [{"body": "ci", "author": {"login": "github-actions", "__typename": "Bot"}},
                               {"body": "not needed", "author": person}]},
        "commits": {"nodes": [{"commit": {"oid": "c1", "authoredDate": "2026-02-28T00:00:00Z", "messageHeadline": "init"}},
                              {"commit": {"oid": "c2", "authoredDate": "2026-03-02T00:00:00Z", "messageHeadline": "fix pom",
                                          "url": "u", "author": {"name": "n", "user": {"login": "agent"}}}}]},
        "firstCommit": {"nodes": [{"commit": {"oid": "c1"}}]},
        "lastCommit": {"nodes": [{"commit": {"oid": "c2", "statusCheckRollup": {"contexts": {"nodes": [
            {"__typename": "CheckRun", "name": "build", "conclusion": "FAILURE", "databaseId": 7,
             "annotations": {"nodes": [{"path": "pom.xml", "message": "release 21 not supported"}]}},
            {"__typename": "CheckRun", "name": "lint", "conclusion": "SUCCESS"}]}}}}]},
    }  # fmt: skip


def test_normalise_and_summarise(dirs):
    ev = rq2.normalise_evidence(graphql_pr(), "o/r", 1, "graphql")
    assert [c["oid"] for c in ev["followup_commits"]] == ["c2"]
    assert ev["issue_comments"][0]["author"] == "maintainer"  # non-bot first
    sm = rq2.summarise(ev, [])
    assert sm["n_changes_requested"] == 1 and sm["n_thread_comments_human"] == 1
    assert sm["failed_checks"] == "build" and "release 21" in sm["annotations"]
    assert "bot text" not in sm["review_text"]
    assert sm["src_review_discussion"] and sm["src_annotations"] and not sm["src_ci_log"]


def test_match_logs_by_head_sha(dirs):
    ev = rq2.normalise_evidence(graphql_pr(), "o/r", 1, "graphql")
    (dirs / "ci_runs" / "o__r.jsonl").write_text(
        json.dumps({"id": 99, "name": "Build", "head_sha": "c2"})
        + "\n"
        + json.dumps({"id": 98, "head_sha": "zzz"})
        + "\n"
    )
    pd.DataFrame({"repo": ["o/r", "o/r"], "run_id": ["99", "98"], "status": ["ok", "ok"]}).to_csv(
        dirs / "ci_index.csv", index=False
    )
    (dirs / "ci_logs" / "o__r").mkdir(parents=True)
    with zipfile.ZipFile(dirs / "ci_logs" / "o__r" / "99.zip", "w") as zf:
        zf.writestr("0_build.txt", "step\nerror: release 21 not supported\n")
    logs = rq2.match_logs(ev)
    assert [lg["run_id"] for lg in logs] == [99]
    sm = rq2.summarise(ev, logs)
    assert sm["src_ci_log"] and "release 21" in sm["log_excerpt"] and sm["n_log_runs"] == 1


def test_evidence_offline_from_raw_record(dirs):
    pop, _ = rq2.build_population(synthetic_prs())
    s, _ = rq2.draw_sample(pop)
    s.to_csv(rq2.D / "rq2_sample.csv", index=False)
    rec = {"number": 1, "pr": graphql_pr()}
    (dirs / "api" / "o__r.jsonl").write_text(json.dumps(rec) + "\n")
    rq2.cmd_evidence(fetch=False, limit=3)
    idx = pd.read_csv(rq2.D / "rq2_evidence_index.csv")
    assert len(idx) == 1 and idx["evidence_origin"].iloc[0] == "raw_collection"
    assert (rq2.D / "evidence" / "o__r__1.json").exists()


def test_kappa_hand_computed():
    # 50 items: both yes 20, A yes/B no 5, A no/B yes 10, both no 15 -> po = .7, pe = .5*.6 + .5*.4 = .5, kappa = .4
    a = ["y"] * 20 + ["y"] * 5 + ["n"] * 10 + ["n"] * 15
    b = ["y"] * 20 + ["n"] * 5 + ["y"] * 10 + ["n"] * 15
    assert rq2.cohen_kappa(a, b) == pytest.approx(0.4)
    assert rq2.cohen_kappa(["a", "b"], ["a", "b"]) == 1.0
    assert rq2.cohen_kappa(["a", "a"], ["a", "a"]) == 1.0
    assert rq2.cohen_kappa([], []) is None


def fill(path_csv, coder_codes):
    df = pd.read_csv(path_csv, dtype=str).fillna("")
    for i, c in enumerate(coder_codes):
        if i < len(df):
            df.loc[i, "primary_code"] = c
    df.to_csv(path_csv, index=False)


def test_sheets_kappa_report_end_to_end(dirs):
    pop, counts = rq2.build_population(synthetic_prs())
    s, info = rq2.draw_sample(pop)
    s.to_csv(rq2.D / "rq2_sample.csv", index=False)
    (rq2.D / "rq2_sampling.json").write_text(json.dumps({"counts": counts, **info}))
    (dirs / "api" / "o__r.jsonl").write_text(
        "".join(json.dumps({"number": n, "pr": graphql_pr()}) + "\n" for n in s["number"])
    )
    rq2.cmd_evidence(fetch=False)
    rq2.cmd_sheets()
    xa = rq2.CODING_DIR / "coding_A.xlsx"
    assert xa.exists() and rq2.export_sheet("A") is None  # never overwritten
    wb = load_workbook(xa)
    assert wb["Coding"].data_validations.dataValidation  # drop-downs present
    assert [c.value for c in wb["Codes"]["A"][1:3]] == ["toolchain_environment", "multi_step_planning"]
    # coders fill the xlsx like a human would
    cal = s[s["calibration"]]["pr_url"].tolist()
    verdicts = {"A": {}, "B": {}}
    for k, url in enumerate(cal):
        verdicts["A"][url] = "toolchain_environment" if k % 2 else "domain_knowledge"
        verdicts["B"][url] = "toolchain_environment" if k % 3 else "domain_knowledge"
    rest = s[~s["calibration"]]
    for r in rest.itertuples():
        verdicts[r.assigned_to][r.pr_url] = (
            "abandoned_no_review" if r.outcome == "rejected" else "unwanted_reviewer_misalignment"
        )
    for coder in "AB":
        wb = load_workbook(rq2.CODING_DIR / f"coding_{coder}.xlsx")
        ws = wb["Coding"]
        head = [c.value for c in ws[1]]
        for row in ws.iter_rows(min_row=2):
            url = row[head.index("PR (click to open)")].value
            if url in verdicts[coder]:
                row[head.index("PRIMARY CODE")].value = verdicts[coder][url]
        wb.save(rq2.CODING_DIR / f"coding_{coder}.xlsx")
    rq2.cmd_sheets()
    a = pd.read_csv(rq2.CODING_DIR / "coding_A.csv", dtype=str).fillna("")
    assert (a["primary_code"] != "").sum() == len(a)
    rq2.cmd_kappa()
    kap = json.loads((rq2.D / "rq2_kappa.json").read_text())
    assert kap["n_pairs"] == len(cal) and kap["overall"] is not None
    dis = pd.read_csv(rq2.D / "rq2_disagreements.csv")
    assert len(dis) == kap["disagreements"] and (rq2.D / "rq2_adjudication.csv").exists() == (len(dis) > 0)
    # third coder adjudicates every disagreement
    if len(dis):
        adj = pd.read_csv(rq2.D / "rq2_adjudication.csv", dtype=str).fillna("")
        adj["final_primary"] = "domain_knowledge"
        adj.to_csv(rq2.D / "rq2_adjudication.csv", index=False)
    rq2.cmd_report()
    summ = json.loads((rq2.R / "rq2_summary.json").read_text())
    assert summ["coding"]["complete"] and summ["coding"]["coded_n"] == len(s)
    tot = summ["table_totals"]
    assert tot["total"] == len(s) and tot["rejected"] + tot["revised"] == len(s)
    assert sum(summ["category_counts"].values()) == len(s)
    assert summ["evidence"]["with_ci_log"] == 0
    tex = (rq2.R / "table_rq2.tex").read_text()
    assert "DevOps-Gym Technical Failures" in tex and "Abandoned" in tex
    assert "Coded PRs: 28 of 28" in (rq2.R / "rq2_report.md").read_text()


def test_invalid_code_rejected_on_import(dirs):
    pop, counts = rq2.build_population(synthetic_prs())
    s, _ = rq2.draw_sample(pop)
    s.to_csv(rq2.D / "rq2_sample.csv", index=False)
    pd.DataFrame({"repo": ["o/r"] * len(s), "number": s["number"], "evidence_origin": "raw_collection", "evidence_any": False,
                  "src_ci_log": False}).to_csv(rq2.D / "rq2_evidence_index.csv", index=False)  # fmt: skip
    rq2.export_sheet("A")
    xa = rq2.CODING_DIR / "coding_A.xlsx"
    wb = load_workbook(xa)
    ws = wb["Coding"]
    head = [c.value for c in ws[1]]
    ws.cell(row=2, column=head.index("PRIMARY CODE") + 1, value="made_up")
    wb.save(xa)
    with pytest.raises(SystemExit):
        rq2.import_sheet("A")


def test_report_without_coding_says_not_available(dirs):
    pop, counts = rq2.build_population(synthetic_prs())
    s, info = rq2.draw_sample(pop)
    s.to_csv(rq2.D / "rq2_sample.csv", index=False)
    (rq2.D / "rq2_sampling.json").write_text(json.dumps({"counts": counts, **info}))
    rq2.cmd_report()
    assert "NOT AVAILABLE" in (rq2.R / "rq2_report.md").read_text()
