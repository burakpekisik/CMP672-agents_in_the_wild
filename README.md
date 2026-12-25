# Agents in the Wild

Research code for **"Do AI Agents Fail in the Wild? An Empirical Study of AI Agents vs. Humans in Build and
CI Tasks"** (CMP 672 – Research Methods in Software Engineering, Hacettepe University).

The study began with a Git feasibility pilot and continued with GitHub API collection and analysis of agent-authored
and human-authored build/CI pull requests in Java and Go repositories.
[Study protocol](docs/protocol.md) · [RQ1 findings](docs/findings/rq1.md) ·
[RQ1 robustness](docs/findings/rq1-robustness.md) · [RQ2 findings](docs/findings/rq2.md) ·
[Manuscript writing notes](docs/findings/manuscript-notes.md)

## Quickstart

Requirements: [uv](https://docs.astral.sh/uv/), git ≥ 2.30, [GitHub CLI](https://cli.github.com/)
authenticated once with `gh auth login` (read-only use), ≥ 20 GB free disk.

```bash
make setup   # uv environment + pinned agent-mining clone (external/, commit 7641d3a)
make check   # verify prerequisites and inputs, write reports/environment.txt
make test    # unit tests
make help    # all targets
```

## Layout

```
configs/                 study.toml (shared definitions), pilot.toml (pilot parameters)
src/agents_in_the_wild/  installable package
  config.py              loads configs/*.toml, defines paths
  common/                helpers shared by all stages
  heuristics/            build/CI file, agent-marker and bot matchers
  pilot/                 git-only pilot pipeline (T02–T07)
  mining/                Git candidate scan and GitHub API collection
  analysis/              RQ1 comparisons and RQ2 reason coding
tests/                   unit tests, mirroring the package
data/<stage>/            raw/ and processed/ data per stage (see data/README.md)
validation/<stage>/      manual verification sheets and API cross-checks
reports/                 environment.txt, open_questions.md, reports/<stage>/ outputs
docs/                    findings, protocol, decision records (ADRs), task specifications
external/                pinned third-party clone (ignored, recreated by `make setup`)
```

## Contributing

Branching, commit conventions and research rules: [CONTRIBUTING.md](CONTRIBUTING.md).
