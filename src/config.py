"""Pilot parameters (fixed by CLAUDE.md; change only after group agreement)."""

from pathlib import Path

# --- Reproducibility -------------------------------------------------------
AGENT_MINING_URL = "https://github.com/labri-progress/agent-mining"
AGENT_MINING_COMMIT = "7641d3a"
SEED = 672

# --- Study window ------------------------------------------------------------
WINDOW_START, WINDOW_END = "2026-01-01", "2026-09-30"  # inclusive
PROBE_FROM = "2025-11-01"     # lower bound used to find the first relevant PR number
SHALLOW_SINCE = "2025-09-01"  # history depth fetched for default branch, branches and PR heads

# --- Pilot size and thresholds ---------------------------------------------
PILOT_N = 300                     # repositories to inspect, in seeded random order
MIN_APR, MIN_HPR = 3, 3
APR_COMMIT_THRESHOLD = "gt_half"  # or "ge_half" (paper: "more than half"; slide 11: ">=50%")
APR_COMMIT_THRESHOLDS = ("gt_half", "ge_half")
PRECISION_SAMPLE = 30
LEAKAGE_SAMPLE = 50               # 25 APR + 25 HPR

# --- Execution ---------------------------------------------------------------
WORKERS = 6
REPO_TIMEOUT_MIN = 20

# --- Paths -------------------------------------------------------------------
ROOT = Path(__file__).resolve().parent.parent
EXTERNAL_DIR = ROOT / "external"
AGENT_MINING_DIR = EXTERNAL_DIR / "agent-mining"
SAMPLING_FRAME_CSV = AGENT_MINING_DIR / "projects_with_agent_traces.csv"
HEURISTICS_JSON_DIR = AGENT_MINING_DIR / "heuristics-json"
PATTERNS_DIR = AGENT_MINING_DIR / "patterns"
DATA_RAW = ROOT / "data" / "raw"
DATA_PROCESSED = ROOT / "data" / "processed"
VALIDATION_DIR = ROOT / "validation"
REPORTS_DIR = ROOT / "reports"

EXPECTED_FRAME_ROWS = 10_278

# Prerequisites (T01)
MIN_GIT_VERSION = (2, 30)
MIN_FREE_DISK_GB = 20
