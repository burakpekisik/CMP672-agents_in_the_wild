"""Date splitting and run filtering of the CI-log archive."""

from agents_in_the_wild.mining import ci_logs


def test_split_days_is_inclusive():
    days = ci_logs.split_days("2026-09-01", "2026-09-30")
    assert len(days) == 30 and days[0] == "2026-09-01" and days[-1] == "2026-09-30"


def test_split_days_single_day():
    assert ci_logs.split_days("2026-09-05", "2026-09-05") == ["2026-09-05"]


def _run(**kw):
    base = {"id": 1, "event": "pull_request", "conclusion": "failure", "created_at": "2026-09-15T10:00:00Z"}
    return base | kw


def test_wanted_filters_event_conclusion_and_window():
    s, e = "2026-09-01", "2026-09-30"
    assert ci_logs.wanted(_run(), s, e)
    assert ci_logs.wanted(_run(event="pull_request_target", conclusion="timed_out"), s, e)
    assert not ci_logs.wanted(_run(event="push"), s, e)
    assert not ci_logs.wanted(_run(conclusion="success"), s, e)
    assert not ci_logs.wanted(_run(created_at="2026-08-31T23:59:59Z"), s, e)
    assert ci_logs.wanted(_run(created_at="2026-09-30T23:59:59Z"), s, e)
    assert not ci_logs.wanted(_run(created_at="2026-10-01T00:00:00Z"), s, e)


def test_run_record_extracts_pr_numbers():
    rec = ci_logs.run_record(
        {"id": 7, "head_repository": {"full_name": "a/b"}, "pull_requests": [{"number": 3}]}
    )
    assert rec["pull_requests"] == [3] and rec["head_repository"] == "a/b"
    assert (
        ci_logs.run_record({"id": 8, "head_repository": None, "pull_requests": None})["pull_requests"] == []
    )


def test_prioritise_keeps_oldest_first_within_groups():
    from agents_in_the_wild.mining.ci_logs import prioritise

    todo = [("r", {"id": i}) for i in (1, 2, 3, 4, 5)]  # already oldest first
    assert [run["id"] for _, run in prioritise(todo, {4, 2})] == [2, 4, 1, 3, 5]
    assert prioritise(todo, set()) == todo
