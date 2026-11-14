# Pilot and Feasibility (draft paragraph)

To assess feasibility before the full API-based collection, we ran a git-only pilot. From the
10,278 repositories in the Agent Mining Repository's list of projects with agent traces (commit
`7641d3a`), 9,838 were still reachable, and 1,202
(368 Java, 834 Go) met our selection criteria (primary language Java or Go,
not a fork, not archived, at least 10 stars). We attempted 300 of them, drawn as a
seeded random sample (seed 672) rather than the first ones in list order, and reconstructed every
pull request from its `refs/pull/*/head` ref; 298 repositories were scanned completely
(2 exceeded the time limit). Within the study window, we identified 10,129
agent-authored and 13,634 human-authored build/CI pull requests; 113 of the
298 scanned repositories already contain at least 3 of each. Agent-authored pull
requests are, however, highly concentrated: one repository (`github/gh-aw`) contributes
69.5% of them, and the median eligible repository has
8 agent-authored and 44
human-authored build/CI pull requests, so the main study must limit per-repository contributions.
A manual check of 30 randomly drawn agent-authored pull requests confirmed 100.0% of them as agent-authored (Wilson 95% CI 88.6%–100.0%). The pilot exposed two pitfalls. First, deriving a pull request's commits as its head
minus the current default branch leaks commits of earlier squash-merged pull requests and long-lived branches
(12.0% of a cross-checked sample of 50 pull requests, versus
4.0% with a leakage-safe range). Second, accepted Copilot review suggestions add an
agent co-author to otherwise human pull requests (115 build/CI pull requests), which
we label as mixed and exclude from both groups. These counts are a feasibility estimate only: git cannot observe
pull-request authors, labels, draft or open state, or base branches, so the final sample will be collected and
labelled through the GitHub API.
