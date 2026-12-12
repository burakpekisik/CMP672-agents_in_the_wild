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


def sample_frame(n=374, n_cal=75):
    return pd.DataFrame(
        {
            "repo": [f"o/r{i % 7}" for i in range(n)], "number": list(range(1, n + 1)),
            "pr_url": [f"https://github.com/o/r{i % 7}/pull/{i + 1}" for i in range(n)],
            "agent": "copilot", "outcome": ["rejected" if i % 3 else "revised" for i in range(n)],
            "revised_basis": "", "calibration": [i < n_cal for i in range(n)],
        }
    )  # fmt: skip


def test_validation_assignment_deterministic_disjoint_balanced():
    s = sample_frame()
    a1, a2 = rq2.assign_validation(s), rq2.assign_validation(s)
    assert a1.equals(a2) and len(a1) == 374
    val = a1[a1["role"] == "validation"]
    assert len(val) == 75 and set(val["number"]) == set(s[s["calibration"]]["number"])
    assert val["validator"].value_counts().to_dict() == {"A": 25, "B": 25, "C": 25}
    assert val["number"].is_unique and (a1[a1["role"] == "llm_only"]["validator"] == "").all()
    assert not a1.equals(rq2.assign_validation(s, seed=1))  # the seed matters


def llm_frame(s, low_every=5):
    return pd.DataFrame(
        {
            "repo": s["repo"], "number": s["number"], "primary_code": "domain_knowledge", "secondary_code": "",
            "confidence": ["low" if i % low_every == 0 else ("high" if i % 2 else "medium") for i in range(len(s))],
            "rationale": "because", "evidence_quote": "q", "model": "claude-sonnet-5-5", "prompt_sha256": "h",
        }
    )  # fmt: skip


def test_review_assignment_disjoint_balanced_and_spot_share():
    s = sample_frame()
    asg = rq2.assign_validation(s)
    llm = llm_frame(s)
    rv = rq2.assign_review(asg, llm)
    assert rv.equals(rq2.assign_review(asg, llm))
    only = asg[asg["role"] == "llm_only"]
    assert set(rv["number"]) <= set(only["number"]) and rv["number"].is_unique
    conf = dict(zip(llm["number"], llm["confidence"], strict=True))
    low = [n for n in only["number"] if conf[n] == "low"]
    assert set(rv[rv["reason"] == "low_confidence"]["number"]) == set(low)
    rest = len(only) - len(low)
    assert (rv["reason"] == "spot_check").sum() == -(-rest // 10)
    assert all(conf[n] != "low" for n in rv[rv["reason"] == "spot_check"]["number"])
    for part in (rv, rv[rv["reason"] == "low_confidence"], rv[rv["reason"] == "spot_check"]):
        c = part["reviewer"].value_counts()
        assert set(c.index) == {"A", "B", "C"} and c.max() - c.min() <= 1


def test_rotation_adjudicator_differs_from_coder():
    assert [rq2.adjudicator_for(x) for x in "ABC"] == ["B", "C", "A"]
    assert all(rq2.adjudicator_for(x) != x for x in "ABC")


def test_wilson_interval():
    lo, hi = rq2.wilson_ci(9, 10)
    assert 55 < lo < 60 and 97 < hi < 99  # Wilson 95% for 9/10: 59.6% to 98.2%
    assert rq2.wilson_ci(0, 0) is None


def human_frame(s, assignment, wrong=()):
    v = assignment[assignment["role"] == "validation"].copy()
    v["primary_code"] = [("toolchain_environment" if n in wrong else "domain_knowledge") for n in v["number"]]
    v["secondary_code"], v["new_code"], v["note"] = "", "", ""
    return v[["repo", "number", "primary_code", "secondary_code", "new_code", "note", "validator"]]


def test_kappa_human_vs_llm():
    s = sample_frame()
    asg = rq2.assign_validation(s)
    llm = llm_frame(s)
    llm.loc[llm["number"] <= 75, "primary_code"] = [
        "domain_knowledge" if n % 2 else "toolchain_environment" for n in range(1, 76)
    ]
    # humans always say domain_knowledge: agree on odd numbers only
    rep = rq2.kappa_report(human_frame(s, asg), llm, 75)
    assert rep["n_pairs"] == 75 and rep["complete"]
    assert rep["percent_agreement_primary"] == pytest.approx(100 * 38 / 75)
    assert rep["overall"] == pytest.approx(0.0, abs=1e-9)  # constant rater: kappa 0
    assert rep["passed"] is False and set(rep["per_human"]) == {"A", "B", "C"}
    full = rq2.kappa_report(human_frame(s, asg), llm_frame(s), 75)
    assert full["overall"] == 1.0 and full["passed"] is True
    part = rq2.kappa_report(human_frame(s, asg).head(10), llm_frame(s), 75)
    assert part["complete"] is False and part["passed"] is None
    dis = rq2.disagreements(human_frame(s, asg), llm)
    assert len(dis) == 37 and (dis["adjudicator"] != dis["validator"]).all()


def test_documented_blank_is_excluded_from_agreement_and_final_counts(dirs):
    s = sample_frame(n=6, n_cal=3)
    asg = rq2.assign_validation(s)
    llm = llm_frame(s)
    val = human_frame(s, asg)
    blank = val["number"] == 1
    val.loc[blank, "primary_code"] = ""
    assert rq2.kappa_report(val, llm, 3)["passed"] is None
    val.loc[blank, ["repo", "number", "validator"]].assign(reason="no applicable code").to_csv(
        rq2.D / "rq2_validation_abstentions.csv", index=False
    )

    abstained = rq2.validation_abstentions(asg, val)
    report = rq2.kappa_report(val, llm, 3, len(abstained))
    assert report["passed"] and report["n_pairs"] == 2 and report["n_abstained"] == 1
    final = rq2.resolve_final(s, asg, llm, pd.DataFrame(), val, None, None, abstained)
    row = final[final["number"] == 1].iloc[0]
    assert row["source"] == "validation_abstained" and row["primary"] == ""
    summary = rq2.build_summary(final, None, {}, report)
    assert summary["coding"]["complete"] and summary["coding"]["coded_n"] == 5

    val.loc[blank, "primary_code"] = "no_evidence"
    with pytest.raises(SystemExit, match="must match blank decisions"):
        rq2.validation_abstentions(asg, val)


def test_final_precedence():
    s = sample_frame(n=12, n_cal=6)
    asg = rq2.assign_validation(s)
    llm = llm_frame(s, low_every=100)
    llm["confidence"] = "high"
    val = human_frame(s, asg, wrong={1, 2})  # numbers 1,2 disagree with the LLM
    adj = pd.DataFrame(
        {
            "repo": s["repo"][:2],
            "number": [1, 2],
            "final_primary": ["project_policy", ""],
            "final_secondary": "",
        }
    )
    rest = [int(n) for n in asg[asg["role"] == "llm_only"]["number"]]
    rva = pd.DataFrame(
        {
            "repo": [f"o/r{(n - 1) % 7}" for n in rest[:3]],
            "number": rest[:3],
            "reason": ["low_confidence", "spot_check", "spot_check"],
            "reviewer": "A",
        }
    )
    rev = pd.DataFrame(
        {
            "repo": rva["repo"][:2],
            "number": rest[:2],
            "review_decision": ["override", "agree"],
            "primary_code": ["no_evidence", ""],
            "secondary_code": "",
            "new_code": "",
        }
    )
    f = rq2.resolve_final(s, asg, llm, rva, val, rev, adj).set_index("number")
    assert f.loc[1, "source"] == "adjudicated" and f.loc[1, "primary"] == "project_policy"
    assert f.loc[2, "source"] == "pending_adjudication"
    assert f.loc[3, "source"] == "validation_agreed" and f.loc[3, "primary"] == "domain_knowledge"
    assert f.loc[rest[0], "source"] == "review_override" and f.loc[rest[0], "primary"] == "no_evidence"
    assert f.loc[rest[1], "source"] == "review_agree" and f.loc[rest[1], "primary"] == "domain_knowledge"
    assert f.loc[rest[2], "source"] == "pending_review"
    assert f.loc[rest[3], "source"] == "llm_accepted"
    none = rq2.resolve_final(s, asg, llm, None, val, None, None)
    assert set(none[none["number"].isin(rest)]["source"]) == {"pending_review_assignment"}
    sc = rq2.spot_check_stats(f.reset_index())
    assert sc["n_assigned"] == 2 and sc["n_reviewed"] == 1 and sc["n_agree"] == 1


def test_llm_check_rejects_bad_files():
    s = sample_frame(n=10, n_cal=2)
    good = llm_frame(s)
    good["prompt_sha256"] = "h"
    assert rq2.llm_errors(good, s, "h") == []
    assert any("missing" in e for e in rq2.llm_errors(good.iloc[1:], s, "h"))
    assert any("more than once" in e for e in rq2.llm_errors(pd.concat([good, good.iloc[:1]]), s, "h"))
    bad = good.copy()
    bad.loc[0, "primary_code"] = "made_up"
    assert any("codebook" in e for e in rq2.llm_errors(bad, s, "h"))
    bad = good.copy()
    bad.loc[0, "secondary_code"] = "nope"
    assert any("secondary" in e for e in rq2.llm_errors(bad, s, "h"))
    bad = good.copy()
    bad.loc[0, "confidence"] = "certain"
    assert any("confidence" in e for e in rq2.llm_errors(bad, s, "h"))
    assert any("prompt_sha256" in e for e in rq2.llm_errors(good, s, "other"))
    assert any("columns" in e for e in rq2.llm_errors(good.drop(columns=["rationale"]), s, "h"))


def test_packet_has_evidence_only_and_respects_truncation(dirs):
    pr = graphql_pr()
    ev = rq2.normalise_evidence(pr, "o/r", 7, "graphql")
    ev["body"] = "x" * 5000
    row = rq2.summarise(ev, [])
    meta = {
        "repo": "o/r",
        "number": 7,
        "pr_url": "https://github.com/o/r/pull/7",
        "agent": "copilot",
        "outcome": "rejected",
        "revised_basis": "",
    }
    md = rq2.render_packet(row, meta)
    assert md == rq2.render_packet(row, meta)  # deterministic
    assert (
        "https://github.com/o/r/pull/7" in md
        and "Outcome: rejected" in md
        and "truncated deterministically" in md
    )
    assert "[truncated]" in md and md.count("x") <= rq2.DESCRIPTION_MAX
    for forbidden in (
        "primary_code",
        "secondary_code",
        "confidence",
        "rationale",
        "PRIMARY CODE",
        "review_decision",
    ):
        assert forbidden not in md


def test_packets_only_for_existing_evidence_and_resumable(dirs):
    pop, _ = rq2.build_population(synthetic_prs())
    s, _ = rq2.draw_sample(pop)
    s.to_csv(rq2.D / "rq2_sample.csv", index=False)
    (dirs / "api" / "o__r.jsonl").write_text(
        "".join(json.dumps({"number": n, "pr": graphql_pr()}) + "\n" for n in s["number"].head(5))
    )
    rq2.cmd_evidence(fetch=False, limit=5)
    st = rq2.cmd_packets()
    assert st["written"] == 5 and st["missing_evidence"] == len(s) - 5
    assert len(list((rq2.D / "packets").glob("*.md"))) == 5
    st2 = rq2.cmd_packets()
    assert st2["written"] == 0 and st2["kept"] == 5


def test_sheets_validation_blind_and_review_shows_llm(dirs, monkeypatch):
    monkeypatch.setitem(rq2.CFG, "review_llm_only", True)
    view = rq2.evidence_view
    # archived CI-log excerpts start with "== run ..."; they must be stored as text, not as Excel formulas
    monkeypatch.setattr(rq2, "evidence_view", lambda row: view(row) | {"log_excerpt": "== run 1 (CI) @ abc"})
    pop, counts = rq2.build_population(synthetic_prs(n_rejected=60, n_revised=30))
    s, info = rq2.draw_sample(pop)
    s.to_csv(rq2.D / "rq2_sample.csv", index=False)
    (rq2.D / "rq2_sampling.json").write_text(json.dumps({"counts": counts, **info}))
    (dirs / "api" / "o__r.jsonl").write_text(
        "".join(json.dumps({"number": n, "pr": graphql_pr()}) + "\n" for n in s["number"])
    )
    rq2.cmd_evidence(fetch=False)
    rq2.cmd_assign()
    asg = pd.read_csv(rq2.D / "rq2_assignment.csv")
    assert rq2.cmd_assign() is None and asg.equals(pd.read_csv(rq2.D / "rq2_assignment.csv"))
    rq2.cmd_sheets("validation")
    xa = rq2.CODING_DIR / "coding_A.xlsx"
    assert xa.exists() and rq2.export_sheet("A") is None  # never overwritten
    ws = load_workbook(xa)["Coding"]
    head = [c.value for c in ws[1]]
    assert not any("LLM" in h for h in head) and ws.max_row - 1 == (asg["validator"] == "A").sum()
    assert all(c.data_type != "f" for r in ws.iter_rows() for c in r)
    assert ws.cell(2, head.index("CI log excerpt (archived)") + 1).value == "== run 1 (CI) @ abc"
    assert all(not str(dv.formula1).startswith("=") for dv in ws.data_validations.dataValidation)
    # humans code blind: A codes its rows
    wb = load_workbook(xa)
    for row in wb["Coding"].iter_rows(min_row=2):
        row[head.index("PRIMARY CODE")].value = "domain_knowledge"
    wb.save(xa)
    rq2.cmd_sheets("validation")
    a = pd.read_csv(rq2.CODING_DIR / "coding_A.csv", dtype=str).fillna("")
    assert (a["primary_code"] == "domain_knowledge").all()
    # LLM file (valid) -> review phase
    llm = llm_frame(s)
    llm["prompt_sha256"] = rq2.prompt_sha256()
    llm.to_csv(rq2.CODING_DIR / "coding_LLM.csv", index=False)
    rq2.cmd_llm_check()
    rq2.cmd_sheets("review")
    rv = pd.read_csv(rq2.D / "rq2_review_assignment.csv")
    assert set(rv["reviewer"]) <= {"A", "B", "C"} and len(rv) > 0
    xr = rq2.CODING_DIR / "review_A.xlsx"
    ws = load_workbook(xr)["Coding"]
    head = [c.value for c in ws[1]]
    assert "LLM rationale" in head and "REVIEW DECISION (agree / override)" in head
    wb = load_workbook(xr)
    first = list(wb["Coding"].iter_rows(min_row=2))[0]
    first[head.index("REVIEW DECISION (agree / override)")].value = "agree"
    first[head.index("PRIMARY CODE")].value = "no_evidence"  # inconsistent: agree with a code
    wb.save(xr)
    with pytest.raises(SystemExit):
        rq2.import_sheet("A", "review")
    first[head.index("PRIMARY CODE")].value = None
    wb.save(xr)
    assert rq2.import_sheet("A", "review")["coded"] == 1
    rq2.cmd_kappa()
    kap = json.loads((rq2.D / "rq2_kappa.json").read_text())
    assert (
        kap["n_validation"] == len(s[s["calibration"]]) and kap["n_pairs"] == (asg["validator"] == "A").sum()
    )
    rq2.cmd_report()
    summ = json.loads((rq2.R / "rq2_summary.json").read_text())
    assert summ["coding"]["sample_n"] == len(s) and not summ["coding"]["complete"]
    assert "NOT AVAILABLE" in (rq2.R / "rq2_report.md").read_text()


def test_disabled_additional_review_uses_llm_codes_even_with_old_review_files(dirs, monkeypatch):
    monkeypatch.setitem(rq2.CFG, "review_llm_only", False)
    s = sample_frame(n=6, n_cal=3)
    asg = rq2.assign_validation(s)
    s.to_csv(rq2.D / "rq2_sample.csv", index=False)
    asg.to_csv(rq2.D / "rq2_assignment.csv", index=False)
    llm = llm_frame(s).assign(prompt_sha256=rq2.prompt_sha256())
    rq2.CODING_DIR.mkdir()
    llm.to_csv(rq2.CODING_DIR / "coding_LLM.csv", index=False)
    old = asg.loc[asg["role"] == "llm_only", ["repo", "number"]].head(1)
    old.assign(reason="low_confidence", reviewer="A").to_csv(rq2.D / "rq2_review_assignment.csv", index=False)
    old.assign(review_decision="override", primary_code="no_evidence", secondary_code="", new_code="").to_csv(
        rq2.CODING_DIR / "review_A.csv", index=False
    )

    final = rq2.final_codes()
    assert set(final.loc[final["number"] > 3, "source"]) == {"llm_accepted"}
    assert set(final.loc[final["number"] > 3, "primary"]) == {"domain_knowledge"}
    assert set(final.loc[final["number"] <= 3, "source"]) == {"pending_validation"}
    assert rq2.spot_check_stats(final)["agreement_pct"] is None


def test_failed_kappa_stops_llm_report_and_exports_remaining_blind_sheets(dirs):
    s = sample_frame(n=20, n_cal=5)
    s.to_csv(rq2.D / "rq2_sample.csv", index=False)
    s[["repo", "number"]].to_csv(rq2.D / "rq2_evidence_index.csv", index=False)
    (rq2.D / "rq2_sampling.json").write_text(json.dumps({"counts": {}}))
    rq2.assign_validation(s).to_csv(rq2.D / "rq2_assignment.csv", index=False)
    llm = llm_frame(s)
    llm["prompt_sha256"] = rq2.prompt_sha256()
    llm["primary_code"] = [
        ["domain_knowledge", "toolchain_environment", "project_policy"][i % 3] for i in range(20)
    ]
    rq2.CODING_DIR.mkdir()
    llm.to_csv(rq2.CODING_DIR / "coding_LLM.csv", index=False)
    asg = rq2.assign_validation(s)
    for c in "ABC":
        v = asg[asg["validator"] == c].copy()
        v["pr_url"], v["agent"], v["outcome"] = "u", "copilot", "rejected"
        v["primary_code"], v["secondary_code"], v["build_error_type"], v["new_code"], v["note"] = (
            "no_evidence",
            "",
            "",
            "",
            "",
        )
        v.to_csv(rq2.CODING_DIR / f"coding_{c}.csv", index=False)
    with pytest.raises(SystemExit, match="falls back to full human coding"):
        rq2.cmd_report()
    assert not (rq2.D / "rq2_final_codes.csv").exists()
    rq2.cmd_kappa()
    assert not (rq2.D / "rq2_adjudication.csv").exists()

    rq2.cmd_sheets("human")
    remaining = rq2.read_codes(rq2.D / "rq2_human_assignment.csv")
    assert remaining["number"].is_unique
    assert set(remaining["number"]) == set(asg.loc[asg["role"] == "llm_only", "number"])
    loads = (
        remaining["coder"].value_counts() + asg.loc[asg["role"] == "validation", "validator"].value_counts()
    )
    assert loads.max() - loads.min() == 1
    source = rq2.CODING_DIR / "human_A.xlsx"
    wb = load_workbook(source)
    head = [cell.value for cell in wb["Coding"][1]]
    assert head == [rq2.SHEET_COLS[c][0] for c in rq2.sheet_columns("validation")]
    assert wb["Coding"].max_row - 1 == (remaining["coder"] == "A").sum()
    wb["Coding"].cell(2, head.index("PRIMARY CODE") + 1).value = "no_evidence"
    wb.save(source)
    wb.close()
    assert rq2.import_sheet("A", "human")["coded"] == 1


def test_report_without_coding_says_not_available(dirs):
    pop, counts = rq2.build_population(synthetic_prs())
    s, info = rq2.draw_sample(pop)
    s.to_csv(rq2.D / "rq2_sample.csv", index=False)
    (rq2.D / "rq2_sampling.json").write_text(json.dumps({"counts": counts, **info}))
    rq2.cmd_report()
    assert "NOT AVAILABLE" in (rq2.R / "rq2_report.md").read_text()


def test_collect_llm_adds_provenance_and_rejects_bad_keys(tmp_path):
    row = {
        "repo": "o/r", "number": 7, "primary_code": "no_evidence", "secondary_code": "",
        "confidence": "low", "rationale": " thin ", "evidence_quote": "",
    }  # fmt: skip
    good = tmp_path / "batch_00.jsonl"
    good.write_text(json.dumps(row) + "\n\n", encoding="utf-8")
    df = rq2.collect_llm([good], "m", "h")
    assert list(df.columns) == list(rq2.LLM_COLS)
    assert (
        df.loc[0, "model"] == "m" and df.loc[0, "prompt_sha256"] == "h" and df.loc[0, "rationale"] == "thin"
    )
    assert df.loc[0, "number"] == 7
    bad = tmp_path / "batch_01.jsonl"
    bad.write_text(json.dumps(row | {"model": "x"}) + "\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="keys"):
        rq2.collect_llm([bad], "m", "h")
    bad.write_text("{not json\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="not JSON"):
        rq2.collect_llm([bad], "m", "h")


# --- build/CI diffs of follow-up commits (decision 6) ------------------------------------------------------------
def commit_payload(n_other=2):
    return {
        "sha": "c2",
        "files": [
            {"filename": "pom.xml", "status": "modified", "additions": 3, "deletions": 1, "patch": "@@ -1 +1 @@\n-a\n+b"},
            {"filename": "src/Main.java", "status": "modified", "additions": 9, "deletions": 0, "patch": "x"},
            {"filename": "go.sum", "status": "modified", "additions": 1, "deletions": 1, "patch": "y"},
            {"filename": ".github/workflows/ci.yml", "status": "added", "additions": 5, "deletions": 0},
        ],
    }  # fmt: skip


def test_commit_filter_keeps_only_buildci_files():
    rec = rq2.filter_commit_files(commit_payload())
    assert [f["filename"] for f in rec["files"]] == [
        "pom.xml",
        ".github/workflows/ci.yml",
    ]  # go.sum never qualifies
    assert rec["n_files_total"] == 4 and rec["n_buildci_files"] == 2 and rec["status"] == "ok"
    assert "patch" in rec["files"][0] and "patch" not in rec["files"][1]  # binary/large: no patch
    assert rec["files_truncated"] is False
    many = {"sha": "s", "files": [{"filename": f"f{i}.txt"} for i in range(300)]}
    assert rq2.filter_commit_files(many)["files_truncated"] is True


def test_cmd_diffs_caches_and_records_status(dirs):
    ev = rq2.normalise_evidence(graphql_pr(), "o/r", 7, "graphql")
    (rq2.D / "evidence").mkdir()
    (rq2.D / "evidence" / "o__r__7.json").write_text(json.dumps(ev))

    class Fake:
        calls = []

        def request(self, args):
            self.calls.append(args)
            return 200, json.dumps(commit_payload())

    st = rq2.cmd_diffs(client=Fake())
    assert st["ok"] == 1 and st["commits_with_buildci_file"] == 1 and st["prs_with_buildci_diff"] == 1
    assert Fake.calls == [["repos/o/r/commits/c2"]]
    rq2.cmd_diffs(client=Fake())  # resumable: cached commits are not fetched again
    assert len(Fake.calls) == 1
    assert (rq2.diffs_dir("o/r") / "c2.json").exists()


def test_cmd_diffs_records_404_without_retry(dirs):
    ev = rq2.normalise_evidence(graphql_pr(), "o/r", 7, "graphql")
    (rq2.D / "evidence").mkdir()
    (rq2.D / "evidence" / "o__r__7.json").write_text(json.dumps(ev))

    class Fake:
        n = 0

        def request(self, args):
            Fake.n += 1
            return 404, "Not Found"

    st = rq2.cmd_diffs(client=Fake())
    assert st["404"] == 1 and Fake.n == 1 and st["prs_with_buildci_diff"] == 0


def test_diff_rendering_limits_determinism_and_presence(dirs):
    ev = rq2.normalise_evidence(graphql_pr(), "o/r", 7, "graphql")
    big = rq2.filter_commit_files(
        {"sha": "c2", "files": [{"filename": f"m{i}/pom.xml", "additions": 1, "deletions": 0, "patch": "p" * 5000} for i in range(10)]}
    )  # fmt: skip
    text = rq2.render_buildci_diffs(ev, {"c2": big})
    assert text == rq2.render_buildci_diffs(ev, {"c2": big})
    assert text.startswith("c2 fix pom") and "m0/pom.xml (+1/-0)" in text
    assert len(text) <= rq2.CFG["diff_section_max_chars"] and text.endswith("[truncated]")
    one = rq2.render_buildci_diffs(ev, {"c2": rq2.filter_commit_files({"sha": "c2", "files": big_one()})})
    assert one.count("p") <= rq2.CFG["diff_patch_max_chars"] + 20 and "[truncated]" in one
    # unavailable / not collected / no build/CI file
    assert "unavailable: HTTP 404" in rq2.render_buildci_diffs(
        ev, {"c2": {"status": "404", "n_buildci_files": 0}}
    )
    assert "not collected" in rq2.render_buildci_diffs(ev, {})
    none = rq2.filter_commit_files({"sha": "c2", "files": [{"filename": "a.java"}]})
    assert rq2.render_buildci_diffs(ev, {"c2": none}) == ""
    assert rq2.render_buildci_diffs(ev, None) == ""


def big_one():
    return [{"filename": "pom.xml", "additions": 1, "deletions": 1, "patch": "p" * 5000}]


def test_packet_section_and_flag(dirs):
    ev = rq2.normalise_evidence(graphql_pr(), "o/r", 7, "graphql")
    meta = {
        "repo": "o/r",
        "number": 7,
        "pr_url": "u",
        "agent": "copilot",
        "outcome": "revised",
        "revised_basis": "",
    }
    with_diff = rq2.summarise(ev, [], None, {"c2": rq2.filter_commit_files(commit_payload())})
    md = rq2.render_packet(with_diff, meta)
    assert (
        "## Build/CI changes in follow-up commits" in md and "pom.xml (+3/-1)" in md and "buildci_diff" in md
    )
    assert f"{rq2.CFG['diff_patch_max_chars']} characters of patch per file" in md
    plain = rq2.render_packet(
        rq2.summarise(ev, [], None, {"c2": rq2.filter_commit_files({"sha": "c2", "files": []})}), meta
    )
    assert "buildci_diff" not in plain.split("## ", 2)[1] and "Evidence available" in plain


def test_prompt_restricts_abandoned_to_rejected_prs():
    text = rq2.prompt_path().read_text("utf-8")
    assert "rejected** PR without any human interaction" in text and "never used for a revised" in text
    assert "revised PR whose reason" in text and "toolchain_environment" in text
    guide = (rq2.prompt_path().parent / "RQ2_CODING_GUIDE.md").read_text("utf-8")
    assert "only for **rejected** PRs" in guide


def test_followups_use_review_anchor(dirs, monkeypatch):
    pr = graphql_pr()  # created 03-01; c1 02-28 (before creation), c2 03-02
    pr["commits"]["nodes"].append(
        {"commit": {"oid": "c3", "authoredDate": "2026-03-05T00:00:00Z", "messageHeadline": "late"}}
    )

    def anchored(basis, at=None):
        monkeypatch.setattr(rq2, "_ANCHORS", {("o/r", 1): {"anchor_basis": basis, "anchor_at": at}})
        return [c["oid"] for c in rq2.normalise_evidence(pr, "o/r", 1, "graphql")["followup_commits"]]

    assert anchored("created") == ["c2", "c3"]
    assert anchored("ready_for_review", "2026-03-03T00:00:00Z") == [
        "c3"
    ]  # c2 is work before ready: not a follow-up
    assert anchored("never_ready") == []


def test_followups_exclude_merges_by_parent_count(dirs, monkeypatch):
    from agents_in_the_wild.common import merge_commits

    pr = graphql_pr()
    for oid, head in (("m1", "Merge trunk into codex/x"), ("m2", "Merge branch 'main'"), ("c4", "real fix")):
        pr["commits"]["nodes"].append(
            {"commit": {"oid": oid, "authoredDate": "2026-03-05T00:00:00Z", "messageHeadline": head}}
        )
    monkeypatch.setattr(
        merge_commits, "load_parent_counts", lambda path=None: {"m1": 2, "m2": 1, "c4": 1, "c2": 1}
    )
    monkeypatch.setattr(rq2, "_ANCHORS", {("o/r", 1): {"anchor_basis": "created", "anchor_at": None}})
    ids = [c["oid"] for c in rq2.normalise_evidence(pr, "o/r", 1, "graphql")["followup_commits"]]
    assert ids == ["c2", "m2", "c4"]  # m1 has two parents; m2 has a merge message but one parent
    monkeypatch.setattr(merge_commits, "load_parent_counts", lambda path=None: {})
    ids = [c["oid"] for c in rq2.normalise_evidence(pr, "o/r", 1, "graphql")["followup_commits"]]
    assert ids == ["c2", "m1", "c4"]  # unknown counts: only the old regex applies (m2 matches it)


def _pop(n_rej=40, n_rev=60):
    rows = []
    for i in range(n_rej + n_rev):
        rev = i >= n_rej
        rows.append(
            {
                "repo": "o/r",
                "number": i + 1,
                "pr_url": f"u{i + 1}",
                "agent": "copilot",
                "outcome": "revised" if rev else "rejected",
                "revised_basis": "buildci_followup" if rev else "",
                "changes_requested_reviews": 0,
            }  # fmt: skip
        )
    return pd.DataFrame(rows)


def test_repair_sample_keeps_eligible_rows_and_replaces_validation(monkeypatch):
    monkeypatch.setitem(
        rq2.CFG, "margin", 0.15
    )  # small target so the synthetic population samples a part of it
    pop = _pop()
    sample, _ = rq2.draw_sample(pop)
    asg = rq2.assign_validation(sample)
    val = asg[asg["role"] == "validation"]
    assert len(val) >= 3
    gone_val = [int(x) for x in val["number"].head(2)]  # two validation rows become ineligible
    gone_other = [int(x) for x in asg[asg["role"] == "llm_only"]["number"].head(3)]
    new_pop = pop[~pop["number"].isin(gone_val + gone_other)].reset_index(drop=True)
    new_sample, new_asg, info, log = rq2.repair_sample(new_pop, sample, asg)
    keys = set(new_sample["number"])
    assert not keys & set(gone_val + gone_other)
    assert keys <= set(new_pop["number"])
    kept_before = set(sample["number"]) - set(gone_val + gone_other)
    assert (
        kept_before <= keys
    )  # every eligible sampled PR is kept (target did not shrink below the kept count)
    # calibration flag and assignment of kept rows unchanged
    old = asg.set_index("number")
    for r in new_asg.itertuples():
        if r.number in kept_before:
            assert (r.role, r.validator) == (old.loc[r.number, "role"], old.loc[r.number, "validator"])
    # dropped validation rows replaced for the same coders
    assert sorted(new_asg[new_asg["role"] == "validation"]["validator"]) == sorted(val["validator"])
    assert (
        info["repair"]["validation_rows_replaced"] == 2
        and info["repair"]["validation_rows_not_replaced"] == 0
    )
    assert len(new_sample) == info["sample_n"]
    assert set(log["action"]) >= {"dropped", "added"}
    # deterministic
    again = rq2.repair_sample(new_pop, sample, asg)
    assert again[0].equals(new_sample) and again[1].equals(new_asg)
    # idempotent: repairing the repaired sample changes nothing
    s2, a2, i2, l2 = rq2.repair_sample(new_pop, new_sample, new_asg)
    assert s2.equals(new_sample) and a2.equals(new_asg) and len(l2) == 0


def test_repair_drops_surplus_only_among_non_validation_rows(monkeypatch):
    monkeypatch.setitem(rq2.CFG, "margin", 0.15)
    pop = _pop()
    sample, _ = rq2.draw_sample(pop)
    asg = rq2.assign_validation(sample)
    # a much smaller population shrinks the allocation: surplus rows must be dropped, validation rows kept
    small = pop[pop["number"].isin(set(sample["number"]))].head(40).reset_index(drop=True)
    new_sample, new_asg, info, log = rq2.repair_sample(small, sample, asg)
    dropped_surplus = log[log["reason"] == "surplus_in_stratum"]
    assert (dropped_surplus["role"] == "llm_only").all()
    still_val = set(asg[asg["role"] == "validation"]["number"]) & set(small["number"])
    assert still_val <= set(new_sample["number"])


def test_restrict_llm_rows_to_sample():
    llm = pd.DataFrame({"repo": ["o/r"] * 4, "number": [1, 2, 3, 1], "primary_code": list("abcd")})
    sample = pd.DataFrame({"repo": ["o/r", "o/r"], "number": [1, 2]})
    out, stat = rq2.restrict_to_sample(llm, sample)
    assert stat == {"raw_rows": 4, "skipped_not_sampled": 1, "superseded_duplicates": 1}
    assert out.set_index("number")["primary_code"].to_dict() == {1: "d", 2: "b"}  # last row of a PR wins
    with pytest.raises(SystemExit, match="no LLM row"):
        rq2.restrict_to_sample(llm, pd.DataFrame({"repo": ["o/r"], "number": [9]}))


def test_packet_sections_and_recode_list(dirs, monkeypatch):
    a = "# t\n\n## Follow-up commits\n\nx1\n\n## Build/CI changes in follow-up commits\n\n(none)\n\n## PR description\n\nd\n"
    b = a.replace("x1", "x1\nm2")
    assert rq2.packet_sections(a) == {
        "Follow-up commits": "x1",
        "Build/CI changes in follow-up commits": "(none)",
    }
    assert rq2.packet_sections(a) != rq2.packet_sections(b)
    assert rq2.packet_sections(a) == rq2.packet_sections(
        a.replace("\nd\n", "\nother\n")
    )  # other sections ignored
    monkeypatch.setattr(rq2, "LLM_BATCH_DIR", rq2.D / "coding" / "llm_batches")
    rq2.LLM_BATCH_DIR.mkdir(parents=True)
    pd.DataFrame({"repo": ["o/r"] * 3, "number": [1, 2, 3]}).to_csv(rq2.D / "rq2_sample.csv", index=False)
    old = dirs / "old"
    old.mkdir()
    (rq2.D / "packets").mkdir()
    for n, (o, nw) in {1: (a, a), 2: (a, b), 3: (a, b)}.items():
        (old / f"o__r__{n}.md").write_text(o)
        (rq2.D / "packets" / f"o__r__{n}.md").write_text(nw)
    (rq2.LLM_BATCH_DIR / "batch_08.txt").write_text(
        "data/analysis/rq2/packets/o__r__3.md\n"
    )  # added: not recoded
    assert rq2.cmd_recode_list(old) == ["data/analysis/rq2/packets/o__r__2.md"]


def test_refresh_followups_from_raw_commits(dirs, monkeypatch):
    from agents_in_the_wild.common import merge_commits

    raw = graphql_pr()
    raw["commits"]["nodes"].append(
        {
            "commit": {
                "oid": "m1",
                "authoredDate": "2026-03-05T00:00:00Z",
                "messageHeadline": "Merge main into x",
            }
        }
    )
    raw["commits"]["nodes"].append(
        {"commit": {"oid": "c9", "authoredDate": "2026-03-06T00:00:00Z", "messageHeadline": "late real"}}
    )
    monkeypatch.setattr(merge_commits, "load_parent_counts", lambda path=None: {"m1": 2, "c9": 1, "c2": 1})
    monkeypatch.setattr(rq2, "_ANCHORS", {})
    ev = rq2.normalise_evidence(graphql_pr(), "o/r", 1, "graphql")
    ev["commit_oids"] = ["c1", "c2"]
    assert rq2.refresh_followups(ev, raw) is True
    assert [c["oid"] for c in ev["followup_commits"]] == ["c2", "c9"] and "c9" in ev["commit_oids"]
    assert rq2.refresh_followups(ev, raw) is False


def test_fetch_graphql_follows_commit_pages(monkeypatch):
    first = graphql_pr()
    first["commits"].update(totalCount=3, pageInfo={"hasNextPage": True, "endCursor": "k"})
    pages = [
        {"data": {"repository": {"pullRequest": first}}},
        {"data": {"repository": {"pullRequest": {"commits": {
            "pageInfo": {"hasNextPage": False, "endCursor": None},
            "nodes": [{"commit": {"oid": "c3", "authoredDate": "2026-03-09T00:00:00Z", "messageHeadline": "x"}}],
        }}}}},
    ]  # fmt: skip
    monkeypatch.setattr(rq2, "graphql", lambda q: pages.pop(0))
    monkeypatch.setattr(rq2, "_ANCHORS", {})
    ev = rq2.fetch_graphql("o/r", 1)
    assert [c["oid"] for c in ev["followup_commits"]] == ["c2", "c3"]
