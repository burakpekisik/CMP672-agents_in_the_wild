import pytest

from agents_in_the_wild.heuristics.bots import default_bots


@pytest.fixture(scope="module")
def bots():
    return default_bots()


@pytest.mark.parametrize(
    "login", ["dependabot[bot]", "renovate[bot]", "github-actions[bot]", "some-app[bot]"]
)
def test_bot_logins(bots, login):
    assert bots.is_bot(login=login)


def test_bot_noreply_email(bots):
    assert bots.is_bot(name="dependabot[bot]", email="49699333+dependabot[bot]@users.noreply.github.com")


def test_human_is_not_bot(bots):
    assert not bots.is_bot(name="Jane Doe", email="jane@example.org", login="janedoe")


@pytest.mark.parametrize("login", ["copilot-swe-agent[bot]", "devin-ai-integration[bot]", "claude[bot]"])
def test_agents_checked_before_bots(bots, login):
    assert not bots.is_bot(login=login)
