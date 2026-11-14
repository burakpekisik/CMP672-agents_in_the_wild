# CMP 672 – Git Pilot (feasibility study)

Feasibility pilot for *"Do AI Agents Fail in the Wild? An Empirical Study of AI Agents vs. Humans in
Build and CI Tasks"* (Hacettepe University, CMP 672).

## Setup (T01)

```bash
uv venv .venv && uv pip install --python .venv/bin/python -r requirements.txt
git clone https://github.com/labri-progress/agent-mining external/agent-mining
git -C external/agent-mining checkout 7641d3a
gh auth login            # once; read-only scopes are enough
.venv/bin/python -m src.setup_check   # checks prerequisites, writes reports/environment.txt
.venv/bin/python -m pytest
```

Parameters live in `src/config.py`. Open definitional questions are in `reports/open_questions.md`.
