"""The loaded parameters must match the fixed definitions in docs/protocol.md."""

from agents_in_the_wild import config


def test_study_definitions():
    assert config.AGENT_MINING_COMMIT == "7641d3a"
    assert (config.WINDOW_START, config.WINDOW_END) == ("2026-01-01", "2026-09-30")
    assert config.LANGUAGES == ("Java", "Go") and config.MIN_STARS == 10
    assert (config.MIN_APR, config.MIN_HPR) == (3, 3)
    assert config.SEED == 672


def test_apr_threshold_is_known():
    assert config.APR_COMMIT_THRESHOLD in config.APR_COMMIT_THRESHOLDS == ("gt_half", "ge_half")


def test_pilot_parameters():
    assert config.PILOT_N == 300
    assert (config.PRECISION_SAMPLE, config.LEAKAGE_SAMPLE) == (30, 50)
    assert config.MIN_GIT_VERSION == (2, 30)


def test_stage_defaults_to_pilot():
    assert config.STAGE == "pilot" and config.SCAN_RANK_MAX == config.PILOT_N
    assert config.STAGE_RAW == config.PILOT_RAW
    assert config.MINING["scan"]["rank_max"] == 1202
