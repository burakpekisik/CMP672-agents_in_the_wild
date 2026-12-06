"""Review anchor rule (decision 7) and the follow-up split it drives."""

from agents_in_the_wild.mining.api_flatten import flatten_pr
from agents_in_the_wild.mining.ready_events import block, review_anchor

from .test_api_flatten import gcommit, pr_node

CREATED = "2026-03-01T12:00:00Z"
READY = {"type": "ReadyForReviewEvent", "createdAt": "2026-03-01T15:00:00Z"}
READY2 = {"type": "ReadyForReviewEvent", "createdAt": "2026-03-05T09:00:00Z"}
CONV = {"type": "ConvertToDraftEvent", "createdAt": "2026-03-01T13:00:00Z"}


def test_created_non_draft_anchors_at_creation():
    a = review_anchor(CREATED, False, [])
    assert (a["anchor_basis"], a["anchor_at"], a["created_as_draft"]) == ("created", CREATED, False)


def test_draft_then_ready_anchors_at_first_ready():
    a = review_anchor(CREATED, False, [READY2, READY])  # unsorted input; the first one counts
    assert a["created_as_draft"] and a["anchor_basis"] == "ready_for_review"
    assert a["anchor_at"] == READY["createdAt"] and a["first_ready_at"] == READY["createdAt"]


def test_non_draft_converted_then_ready_keeps_created_at():
    a = review_anchor(CREATED, False, [CONV, READY])
    assert not a["created_as_draft"] and a["anchor_basis"] == "created" and a["anchor_at"] == CREATED
    assert a["first_convert_to_draft_at"] == CONV["createdAt"]


def test_ready_then_converted_later_is_still_created_as_draft():
    a = review_anchor(
        CREATED, True, [READY, {"type": "ConvertToDraftEvent", "createdAt": "2026-03-09T00:00:00Z"}]
    )
    assert a["created_as_draft"] and a["anchor_at"] == READY["createdAt"]


def test_never_ready_draft_has_infinite_anchor():
    a = review_anchor(CREATED, True, [])
    assert a["created_as_draft"] and a["anchor_basis"] == "never_ready" and a["anchor_at"] is None


def test_only_convert_events_means_created_ready():
    a = review_anchor(CREATED, True, [CONV])
    assert not a["created_as_draft"] and a["anchor_basis"] == "created"


def test_query_filters_event_types_and_pages():
    q = block(7)
    assert "READY_FOR_REVIEW_EVENT" in q and "CONVERT_TO_DRAFT_EVENT" in q and "hasNextPage" in q


# --- the follow-up split ----------------------------------------------------------------------------
def copilot_like_commits():
    return [
        gcommit("c1", authored="2026-03-01T12:05:00Z", adds=2, dels=0),  # work after creation, before ready
        gcommit("c2", authored="2026-03-01T14:00:00Z", adds=4, dels=1),
        gcommit("c3", authored="2026-03-02T10:00:00Z", adds=7, dels=3),  # real follow-up
        gcommit("m1", subject="Merge branch 'main' into x", authored="2026-03-02T11:00:00Z", adds=500),
    ]


def flat(commits, anchor):
    node = pr_node(commits)
    rec = {"pr": node, "flags": {"commits_truncated": False}, "number": node["number"]}
    return flatten_pr("o/r", rec, None, None, anchor=anchor)


def test_creation_anchor_counts_draft_work_as_followup():
    row = flat(copilot_like_commits(), {"anchor_basis": "created"})
    assert row["followup_commits"] == 3 and row["initial_lines"] == 0
    assert row["anchor_basis"] == "created"


def test_ready_anchor_moves_draft_work_to_initial():
    anchor = {"anchor_basis": "ready_for_review", "anchor_at": "2026-03-01T15:00:00Z"}
    row = flat(copilot_like_commits(), anchor)
    assert row["followup_commits"] == 1 and row["lines_changed_after"] == 10
    assert row["initial_lines"] == 7  # c1 + c2 (sync merge ignored)
    assert row["followup_commits_by_commit_date"] == 1
    # sensitivity columns keep the creation-anchored values
    assert row["followup_commits_since_creation"] == 3 and row["initial_lines_since_creation"] == 0
    assert row["anchor_basis"] == "ready_for_review"


def test_commit_at_the_anchor_is_initial():
    anchor = {"anchor_basis": "ready_for_review", "anchor_at": "2026-03-02T10:00:00Z"}
    assert flat(copilot_like_commits(), anchor)["followup_commits"] == 0


def test_never_ready_has_no_followups():
    row = flat(copilot_like_commits(), {"anchor_basis": "never_ready", "anchor_at": None})
    assert row["followup_commits"] == 0 and row["lines_changed_after"] == 0 and row["initial_lines"] == 17
    assert row["followup_commits_since_creation"] == 3


def test_missing_anchor_gives_na_followup_measures():
    row = flat(copilot_like_commits(), None)
    assert row["followup_commits"] is None and row["initial_lines"] is None
    assert row["buildci_changed_review"] is None and row["anchor_basis"] is None
    assert row["followup_commits_since_creation"] == 3  # the sensitivity columns do not need the anchor


# --- truncation / pagination ---------------------------------------------------------------------------
class FakeCollector:
    """Serves timeline pages; `endless` keeps claiming another page (truncation)."""

    def __init__(self, endless=False):
        self.endless, self.calls = endless, 0

    def run(self, query, repo, kind, n):
        self.calls += 1
        more = self.endless or self.calls < 2
        node = {"__typename": "ConvertToDraftEvent", "createdAt": f"2026-03-0{self.calls}T00:00:00Z"}
        page = {"pageInfo": {"hasNextPage": more, "endCursor": "c"}, "nodes": [node]}
        return {"data": {"repository": {"pullRequest": {"timelineItems": page}}}}


def first_page(has_next):
    node = {"__typename": "ReadyForReviewEvent", "createdAt": READY["createdAt"]}
    t = {"pageInfo": {"hasNextPage": has_next, "endCursor": "c0"}, "nodes": [node]}
    return {"number": 1, "isDraft": False, "createdAt": CREATED, "timelineItems": t}


def test_pagination_collects_all_pages():
    from agents_in_the_wild.mining.ready_events import complete

    rec = complete(FakeCollector(), "o/r", first_page(True))
    assert [e["type"] for e in rec["events"]] == ["ReadyForReviewEvent", "ConvertToDraftEvent"]
    assert rec["truncated"] is False


def test_page_cap_sets_truncated_flag():
    from agents_in_the_wild.mining.ready_events import complete

    col = FakeCollector(endless=True)
    rec = complete(col, "o/r", first_page(True))
    assert rec["truncated"] is True and col.calls > 1
