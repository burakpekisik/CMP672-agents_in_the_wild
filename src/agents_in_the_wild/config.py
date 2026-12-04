"""Study and pilot parameters, loaded from configs/*.toml, plus repository paths.

Parameters live in versioned TOML files (configs/study.toml, configs/pilot.toml), not in code.
This module exposes them as constants so that every script reads one source of truth.
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = ROOT / "configs"


def _load(name: str) -> dict:
    with open(CONFIG_DIR / name, "rb") as fh:
        return tomllib.load(fh)


STUDY = _load("study.toml")
PILOT = _load("pilot.toml")
MINING = _load("mining.toml")
ANALYSIS = _load("analysis.toml")

# --- Study-wide definitions (configs/study.toml) ---------------------------
AGENT_MINING_URL: str = STUDY["sampling_frame"]["agent_mining_url"]
AGENT_MINING_COMMIT: str = STUDY["sampling_frame"]["agent_mining_commit"]
EXPECTED_FRAME_ROWS: int = STUDY["sampling_frame"]["expected_rows"]
LANGUAGES: tuple[str, ...] = tuple(STUDY["selection"]["languages"])
MIN_STARS: int = STUDY["selection"]["min_stars"]
WINDOW_START: str = STUDY["window"]["start"]
WINDOW_END: str = STUDY["window"]["end"]
APR_COMMIT_THRESHOLD: str = STUDY["classification"]["apr_commit_threshold"]
APR_COMMIT_THRESHOLDS: tuple[str, ...] = tuple(STUDY["classification"]["apr_commit_thresholds"])
MIN_APR: int = STUDY["eligibility"]["min_apr"]
MIN_HPR: int = STUDY["eligibility"]["min_hpr"]
SEED: int = STUDY["reproducibility"]["seed"]

# --- Pilot parameters (configs/pilot.toml) ---------------------------------
PROBE_FROM: str = PILOT["scan"]["probe_from"]
SHALLOW_SINCE: str = PILOT["scan"]["shallow_since"]
PILOT_N: int = PILOT["scan"]["pilot_n"]
WORKERS: int = PILOT["scan"]["workers"]
REPO_TIMEOUT_MIN: int = PILOT["scan"]["repo_timeout_min"]
PRECISION_SAMPLE: int = PILOT["validation"]["precision_sample"]
LEAKAGE_SAMPLE: int = PILOT["validation"]["leakage_sample"]
MIN_GIT_VERSION: tuple[int, ...] = tuple(int(x) for x in PILOT["prerequisites"]["min_git_version"].split("."))
MIN_FREE_DISK_GB: int = PILOT["prerequisites"]["min_free_disk_gb"]

if APR_COMMIT_THRESHOLD not in APR_COMMIT_THRESHOLDS:
    raise ValueError(f"apr_commit_threshold must be one of {APR_COMMIT_THRESHOLDS}")

# --- Mining parameters (configs/mining.toml) ----------------------------------
CI_LOGS: dict = MINING["ci_logs"]
API: dict = MINING["api"]

# --- Paths -------------------------------------------------------------------
EXTERNAL_DIR = ROOT / "external"
AGENT_MINING_DIR = EXTERNAL_DIR / "agent-mining"
SAMPLING_FRAME_CSV = AGENT_MINING_DIR / "projects_with_agent_traces.csv"
HEURISTICS_JSON_DIR = AGENT_MINING_DIR / "heuristics-json"
PATTERNS_DIR = AGENT_MINING_DIR / "patterns"

REPORTS_DIR = ROOT / "reports"  # shared: environment.txt, open_questions.md

# Stage-specific trees: every stage (pilot, later mining/analysis) gets its own
# data/<stage>/{raw,processed}, validation/<stage>/ and reports/<stage>/.
PILOT_RAW = ROOT / "data" / "pilot" / "raw"
PILOT_PROCESSED = ROOT / "data" / "pilot" / "processed"
PILOT_VALIDATION = ROOT / "validation" / "pilot"
PILOT_REPORTS = REPORTS_DIR / "pilot"

MINING_RAW = ROOT / "data" / "mining" / "raw"
MINING_PROCESSED = ROOT / "data" / "mining" / "processed"
MINING_REPORTS = REPORTS_DIR / "mining"

ANALYSIS_PROCESSED = ROOT / "data" / "analysis" / "processed"
ANALYSIS_REPORTS = REPORTS_DIR / "analysis"

# --- Stage selection for the shared git scan/classify pipeline ---------------
# AITW_STAGE=pilot (default) or mining selects the data tree, the report tree and the rank range.
# The repository order always comes from the pilot stage (data/pilot/processed/pilot_order.csv).
STAGE: str = os.environ.get("AITW_STAGE", "pilot")
if STAGE == "pilot":
    STAGE_RAW, STAGE_PROCESSED, STAGE_REPORTS = PILOT_RAW, PILOT_PROCESSED, PILOT_REPORTS
    SCAN_RANK_MAX = PILOT_N
elif STAGE == "mining":
    STAGE_RAW, STAGE_PROCESSED, STAGE_REPORTS = MINING_RAW, MINING_PROCESSED, MINING_REPORTS
    SCAN_RANK_MAX = MINING["scan"]["rank_max"]
    # scan settings must stay identical to the pilot (validated rules); fail loudly otherwise
    for _k in ("probe_from", "shallow_since", "repo_timeout_min"):
        if MINING["scan"][_k] != PILOT["scan"][_k]:
            raise ValueError(f"configs/mining.toml scan.{_k} differs from pilot.toml")
    WORKERS = MINING["scan"]["workers"]
else:
    raise ValueError("AITW_STAGE must be 'pilot' or 'mining'")
